"""Regression tests for Item 4 audit fixes: P1-4, P1-5, P1-6, and P2-1."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from asl_harness import deepseek, history, management, portable, sync
from asl_harness.workspace import HarnessError, Workspace, package_fingerprint
from test_history import git, repository
from test_mode_only import _environment, _write


# ---------------------------------------------------------------------------
# P1-4: Case-insensitive & extension-aware secret filtering in DeepSeek base copy
# ---------------------------------------------------------------------------

def _base_preset(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "agent.cordis.yml").write_text(
        "- id: persona\n  name: '@deepseek-ai/dsh-persona'\n  config:\n    text: base\n"
        "- id: skill-filesystem\n  name: '@deepseek-ai/dsh-skill-filesystem'\n  config:\n    includeDefaultRoots: false\n",
        encoding="utf-8",
    )
    return path


def test_deepseek_base_copy_filters_case_insensitive_and_key_secret_files(tmp_path: Path) -> None:
    root = _environment(tmp_path / "env")
    base = _base_preset(tmp_path / "base-preset")
    for secret in (".env", ".ENV", ".ENV.local", "sample.pem", "cert.PEM", "tls.KEY", "id_rsa", "id_ed25519"):
        (base / secret).write_text("synthetic-placeholder-only\n", encoding="utf-8")
    (base / ".env.example").write_text("API_KEY=<placeholder>\n", encoding="utf-8")

    output = tmp_path / "asl-creator-studio"
    ws = Workspace.open(root, mode_id="creator-studio")
    deepseek.export_preset(ws, "creator-studio", base, output)

    for secret in (".env", ".ENV", ".ENV.local", "sample.pem", "cert.PEM", "tls.KEY", "id_rsa", "id_ed25519"):
        assert not (output / secret).exists(), f"{secret} must be filtered from base preset copy"
    assert (output / ".env.example").is_file()


@pytest.mark.parametrize("secret_name", [".ENV.local", "sample.pem", "server.KEY"])
def test_authored_skill_secret_files_still_rejected_explicitly(tmp_path: Path, secret_name: str) -> None:
    root = _environment(tmp_path / "env")
    (root / "skills/creator" / secret_name).write_text("synthetic-placeholder\n", encoding="utf-8")
    with pytest.raises(HarnessError) as exc:
        Workspace.open(root)
    assert exc.value.code == "SECRET_FILE_PRESENT"
    assert secret_name in str(exc.value)


# ---------------------------------------------------------------------------
# P1-5: Cooperative write-lock diagnostics & cross-process ENVIRONMENT_BUSY
# ---------------------------------------------------------------------------

def test_lock_directory_precedence_prefers_env_override_over_user_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_dir = tmp_path / "user-cache"
    override_dir = tmp_path / "explicit-locks"
    monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    monkeypatch.delenv("ASL_HARNESS_LOCK_DIR", raising=False)
    assert sync._lock_directory() == (cache_dir / "asl-harness" / "locks").resolve()

    monkeypatch.setenv("ASL_HARNESS_LOCK_DIR", str(override_dir))
    assert sync._lock_directory() == override_dir.resolve()


def test_lock_directory_occupied_by_regular_file_raises_clear_harness_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("occupied\n", encoding="utf-8")
    env = tmp_path / "env"
    env.mkdir()

    # Case 1: Lock dir itself is a regular file
    monkeypatch.setenv("ASL_HARNESS_LOCK_DIR", str(blocker))
    with pytest.raises(HarnessError) as exc:
        with sync.environment_write_lock(env):
            pass
    assert exc.value.code == "LOCK_DIR_UNAVAILABLE"
    assert str(blocker.resolve()) in str(exc.value)

    # Case 2: Parent of lock dir is a regular file
    nested = blocker / "locks"
    monkeypatch.setenv("ASL_HARNESS_LOCK_DIR", str(nested))
    with pytest.raises(HarnessError) as exc2:
        with sync.environment_write_lock(env):
            pass
    assert exc2.value.code == "LOCK_DIR_UNAVAILABLE"
    assert str(nested.resolve()) in str(exc2.value)


def test_cross_process_lock_contention_returns_environment_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock_dir = tmp_path / "shared-locks"
    env = tmp_path / "env"
    env.mkdir()
    monkeypatch.setenv("ASL_HARNESS_LOCK_DIR", str(lock_dir))

    child_env = {**os.environ, "ASL_HARNESS_LOCK_DIR": str(lock_dir), "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    holder_code = (
        "import sys, time\n"
        "from asl_harness.sync import environment_write_lock\n"
        "with environment_write_lock(sys.argv[1]):\n"
        "    print('LOCKED', flush=True)\n"
        "    sys.stdin.readline()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(env)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=child_env,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "LOCKED"
        with pytest.raises(HarnessError) as exc:
            with sync.environment_write_lock(env):
                pass
        assert exc.value.code == "ENVIRONMENT_BUSY"
    finally:
        if proc.stdin:
            proc.stdin.write("release\n")
            proc.stdin.flush()
            proc.stdin.close()
        proc.wait(timeout=10)

    # Once holder exits, lock is cleanly acquirable again
    with sync.environment_write_lock(env):
        pass


# ---------------------------------------------------------------------------
# P1-6: v0.3 legacy snapshot restore / portable import scaffold + WorkBuddy cleanup
# ---------------------------------------------------------------------------

def test_restore_mode_from_v03_git_snapshot_previews_and_upgrades_without_mutating_history(tmp_path: Path) -> None:
    root = repository(tmp_path / "repo")
    mode_dir = root / "modes/creator-studio"
    v04_yaml = (mode_dir / "mode.yaml").read_text(encoding="utf-8")

    # Commit a historical v0.3 snapshot without architecture
    v03_yaml = (
        "apiVersion: asl-wep/v0.3.0\n"
        "kind: ModeProjection\n"
        "metadata:\n"
        "  id: creator-studio\n"
        "spec:\n"
        "  skills:\n"
        "    - creator\n"
    )
    (mode_dir / "MODE.md").write_text("# Legacy v0.3 Mode\n\nOriginal v0.3 body.\n", encoding="utf-8")
    (mode_dir / "mode.yaml").write_text(v03_yaml, encoding="utf-8")
    git(root, "add", "modes/creator-studio")
    git(root, "commit", "-m", "v0.3 snapshot")
    v03_rev = git(root, "rev-parse", "HEAD")

    # Advance HEAD back to valid v0.4
    (mode_dir / "MODE.md").write_text("# Current v0.4 Mode\n", encoding="utf-8")
    (mode_dir / "mode.yaml").write_text(v04_yaml, encoding="utf-8")
    git(root, "add", "modes/creator-studio")
    git(root, "commit", "-m", "upgrade to v0.4")

    # Browsing history still reads the original v0.3 snapshot cleanly
    detail = history.history(root, mode="creator-studio", revision=v03_rev)
    assert detail["snapshot"]["architecture"] is None
    assert detail["snapshot"]["skills"] == ["creator"]

    expected = package_fingerprint(mode_dir)
    # Preview restore (--check) succeeds with explicit v0.4 migration scaffold without touching disk
    preview = history.restore_mode(root, "creator-studio", v03_rev, expected=expected, check=True)
    assert preview["check"] is True
    assert preview["migration"]["upgraded"] is True
    assert preview["migration"]["fromVersion"] == "asl-wep/v0.3.0"
    assert preview["migration"]["toVersion"] == "asl-wep/v0.4.0"
    assert set(preview["migration"]["architecture"]["shared"]) == {"creator", "foundation"}
    assert (mode_dir / "MODE.md").read_text(encoding="utf-8") == "# Current v0.4 Mode\n"

    # Applying restore writes valid v0.4 and keeps original Git v0.3 blob immutable
    applied = history.restore_mode(root, "creator-studio", v03_rev, expected=expected)
    assert applied["migration"]["upgraded"] is True
    assert "Legacy v0.3 Mode" in (mode_dir / "MODE.md").read_text(encoding="utf-8")
    reloaded = Workspace.open(root)
    assert reloaded.modes["creator-studio"].api_version == "asl-wep/v0.4.0"
    assert set(reloaded.modes["creator-studio"].architecture["shared"]) == {"creator", "foundation"}
    assert git(root, "show", f"{v03_rev}:modes/creator-studio/mode.yaml").strip() == v03_yaml.strip()


def test_portable_import_upgrades_v03_mode_pack_safely_without_modifying_source(tmp_path: Path) -> None:
    source = _environment(tmp_path / "src-env")
    pack_zip = tmp_path / "v03-mode.zip"
    portable.export_pack(source, "creator-studio", pack_zip)

    # Rewrite mode.yaml inside a fresh ZIP to an authentic v0.3 exported pack (no architecture)
    v03_pack = tmp_path / "legacy-v03-pack.zip"
    v03_yaml = (
        "apiVersion: asl-wep/v0.3.0\n"
        "kind: ModeProjection\n"
        "metadata:\n"
        "  id: creator-studio\n"
        "spec:\n"
        "  skills:\n"
        "    - creator\n"
    ).encode("utf-8")
    with zipfile.ZipFile(pack_zip, "r") as zin:
        files = {name: zin.read(name) for name in zin.namelist()}
    mode_yaml_key = f"{portable.NAMESPACE}/modes/creator-studio/mode.yaml"
    files[mode_yaml_key] = v03_yaml
    manifest = json.loads(files["plugin.json"].decode("utf-8"))
    manifest["extensions"][portable.NAMESPACE]["files"][mode_yaml_key] = hashlib.sha256(v03_yaml).hexdigest()
    files["plugin.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with zipfile.ZipFile(v03_pack, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name, data in sorted(files.items()):
            zout.writestr(name, data)

    before_pack_bytes = v03_pack.read_bytes()
    inspected = portable.inspect_pack(v03_pack)
    assert inspected["migration"]["upgraded"] is True
    assert inspected["migration"]["fromVersion"] == "asl-wep/v0.3.0"
    assert inspected["migration"]["toVersion"] == "asl-wep/v0.4.0"

    target = tmp_path / "target-env"
    checked = portable.import_pack(v03_pack, target, check=True)
    assert checked["migration"]["upgraded"] is True
    assert not target.exists()

    imported = portable.import_pack(v03_pack, target, expected=checked["fingerprint"])
    assert imported["migration"]["upgraded"] is True
    ws = Workspace.open(target)
    assert ws.modes["creator-studio"].api_version == "asl-wep/v0.4.0"
    assert set(ws.modes["creator-studio"].architecture["shared"]) == {"creator", "foundation"}
    # Original v0.3 pack remains completely untouched
    assert v03_pack.read_bytes() == before_pack_bytes


def test_no_workbuddy_leftovers_in_navigation_doc_and_e2e() -> None:
    repo = Path(__file__).resolve().parents[1]
    for rel in ("docs/architecture/02d-app-navigation.md", "desktop/e2e/agent-results.cjs"):
        content = (repo / rel).read_text(encoding="utf-8").lower()
        assert "workbuddy" not in content, f"WorkBuddy leftover still present in {rel}"
        assert "codebuddy" not in content, f"CodeBuddy leftover still present in {rel}"


# ---------------------------------------------------------------------------
# P2-1: evolves_from DAG acyclicity check & consistent parent error message
# ---------------------------------------------------------------------------

def test_evolves_from_rejects_cycles_and_reports_consistent_missing_parent(tmp_path: Path) -> None:
    root = _environment(tmp_path / "env")

    def write_arch(workflows: list[dict]) -> None:
        _write(
            root / "modes/creator-studio/mode.yaml",
            yaml.safe_dump(
                {
                    "apiVersion": "asl-wep/v0.4.0",
                    "kind": "ModeProjection",
                    "metadata": {"id": "creator-studio"},
                    "spec": {
                        "skills": ["creator"],
                        "architecture": {"shared": [], "workflows": workflows},
                    },
                },
                allow_unicode=True,
                sort_keys=False,
            ),
        )

    # 2-node cycle: flow-a -> flow-b -> flow-a
    write_arch([
        {"id": "flow-a", "title": "A", "description": "desc A", "kind": "core",
         "evolves_from": "flow-b", "skills": ["creator"], "edges": []},
        {"id": "flow-b", "title": "B", "description": "desc B", "kind": "variant",
         "evolves_from": "flow-a", "skills": ["foundation"], "edges": []},
    ])
    with pytest.raises(HarnessError) as exc:
        Workspace.open(root)
    assert exc.value.code == "MODE_INVALID"
    assert "循环" in str(exc.value)

    # 3-node cycle: flow-a -> flow-b -> flow-c -> flow-a
    write_arch([
        {"id": "flow-a", "title": "A", "description": "desc A", "evolves_from": "flow-b",
         "skills": ["creator"], "edges": []},
        {"id": "flow-b", "title": "B", "description": "desc B", "evolves_from": "flow-c",
         "skills": ["foundation"], "edges": []},
        {"id": "flow-c", "title": "C", "description": "desc C", "evolves_from": "flow-a",
         "skills": ["creator"], "edges": []},
    ])
    with pytest.raises(HarnessError) as exc3:
        Workspace.open(root)
    assert exc3.value.code == "MODE_INVALID"
    assert "循环" in str(exc3.value)

    # Missing parent reports consistent wording (not misleadingly saying "核心 Workflow")
    write_arch([
        {"id": "flow-a", "title": "A", "description": "desc A", "evolves_from": "missing-parent",
         "skills": ["creator", "foundation"], "edges": []},
    ])
    with pytest.raises(HarnessError) as exc_missing:
        Workspace.open(root)
    assert exc_missing.value.code == "MODE_INVALID"
    assert "上游 Workflow 不存在" in str(exc_missing.value)
    assert "核心 Workflow" not in str(exc_missing.value)

    # Valid DAG (variant2 -> variant1 -> core) + feedback edges inside a workflow remain valid!
    write_arch([
        {"id": "core-flow", "title": "Core", "description": "core desc", "kind": "core",
         "skills": ["creator", "foundation"],
         "edges": [
             {"from": "foundation", "to": "creator", "label": "输入"},
             {"from": "creator", "to": "foundation", "label": "反馈回路"},
         ]},
        {"id": "v1", "title": "V1", "description": "v1 desc", "kind": "variant",
         "evolves_from": "core-flow", "skills": ["creator"], "edges": []},
        {"id": "v2", "title": "V2", "description": "v2 desc", "kind": "optional",
         "evolves_from": "v1", "skills": ["foundation"], "edges": []},
    ])
    ws = Workspace.open(root)
    assert [w["id"] for w in ws.modes["creator-studio"].architecture["workflows"]] == ["core-flow", "v1", "v2"]
