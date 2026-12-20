"""Regression tests for P1-3: unified workflows/ visibility, fingerprinting, validation, and export contract."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from asl_harness import commands, management
from asl_harness.adapters import project_mode, verify_mode_projection
from asl_harness.portable import export_pack, import_pack
from asl_harness.workspace import HarnessError, Workspace
from test_mode_only import _environment, _write


def test_mode_workflows_included_in_catalog_files_fingerprint_drift_mermaid_and_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _environment(tmp_path / "env")
    mode_wf = root / "modes/creator-studio/workflows/outline.md"
    _write(
        mode_wf,
        "# Outline Workflow\n\n```mermaid\nflowchart LR\n  A[选题] --> B[大纲]\n```\n",
    )

    # 1. Visible in environment.catalog and mode.files
    cat = management.catalog(root)
    mode_entry = next(m for m in cat["modes"] if m["id"] == "creator-studio")
    assert mode_entry["workflowFiles"] == ["workflows/outline.md"]
    files_report = management.mode_files(root, "creator-studio", "workflows/outline.md")
    assert "Outline Workflow" in files_report["document"]
    assert any(item["path"] == "workflows/outline.md" for item in files_report["files"])

    # 2. Validated by workspace.validate (including Mermaid inside modes/<id>/workflows/)
    assert commands.main(["workspace.validate", "--workspace", str(root)]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["diagrams"]["validated"] >= 1
    assert validated["modes"][0]["workflowFiles"] == ["workflows/outline.md"]

    # 3. Projected to host and drift detected when modes/<id>/workflows/outline.md changes
    project = tmp_path / "project"
    ws = Workspace.open(root, mode_id="creator-studio")
    before_fp = ws.source_fingerprint("creator-studio")
    project_mode(ws, project, "creator-studio", host_id="codex-app")
    assert "workflows/outline.md" in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert verify_mode_projection(ws, project, "creator-studio", host_id="codex-app") == []

    # Mutate modes/creator-studio/workflows/outline.md -> host.verify MUST detect drift!
    _write(mode_wf, "# Outline Workflow v2\n\nUpdated steps.\n")
    ws_after = Workspace.open(root, mode_id="creator-studio")
    assert ws_after.source_fingerprint("creator-studio") != before_fp
    warnings = verify_mode_projection(ws_after, project, "creator-studio", host_id="codex-app")
    assert warnings, "host.verify must report drift after modifying modes/<id>/workflows/outline.md"

    # 4. Included in portable mode.export & mode.import
    pack = tmp_path / "creator-studio.zip"
    exported = export_pack(root, "creator-studio", pack)
    assert any(path.endswith("/modes/creator-studio/workflows/outline.md") for path in exported["files"])
    imported_env = tmp_path / "imported-env"
    import_pack(pack, imported_env)
    assert (imported_env / "modes/creator-studio/workflows/outline.md").read_text(encoding="utf-8") == (
        "# Outline Workflow v2\n\nUpdated steps.\n"
    )

    # 5. Bad Mermaid inside modes/<id>/workflows/outline.md is rejected by workspace.validate
    _write(mode_wf, "# Broken\n\n```mermaid\nflowchart LR\n  A --->>> B\n```\n")
    assert commands.main(["workspace.validate", "--workspace", str(root)]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"]["code"] == "MERMAID_RENDER_FAILED"


def test_root_workflows_catalog_validation_secret_isolation_and_export_boundary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _environment(tmp_path / "env")
    root_wf = root / "workflows/shared-guide.md"
    _write(
        root_wf,
        "# Shared Workflow Guide\n\n```mermaid\nflowchart LR\n  X --> Y\n```\n",
    )

    # Visible in catalog and workspace.validate
    cat = management.catalog(root)
    assert cat["workflows"] == ["workflows/shared-guide.md"]
    assert cat["issues"] == []
    assert commands.main(["workspace.validate", "--workspace", str(root)]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["workflows"] == ["workflows/shared-guide.md"]
    assert validated["diagrams"]["validated"] >= 1

    # Explicitly NOT exported in single-Mode portable pack and NOT causing single-Mode drift
    pack = tmp_path / "pack.zip"
    exported = export_pack(root, "creator-studio", pack)
    assert not any("shared-guide.md" in path for path in exported["files"])

    project = tmp_path / "project"
    ws = Workspace.open(root, mode_id="creator-studio")
    project_mode(ws, project, "creator-studio", host_id="codex-app")
    _write(root_wf, "# Shared Workflow Guide v2\n")
    assert verify_mode_projection(
        Workspace.open(root, mode_id="creator-studio"), project, "creator-studio", host_id="codex-app"
    ) == []

    # Broken Mermaid in root workflows/ is rejected by workspace.validate
    _write(root_wf, "# Broken\n\n```mermaid\nflowchart LR\n  A --->>> B\n```\n")
    assert commands.main(["workspace.validate", "--workspace", str(root)]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "MERMAID_RENDER_FAILED"
    _write(root_wf, "# Shared Workflow Guide\n")

    # Secret file in root workflows/ is rejected by strict workspace.validate AND isolated in catalog issues
    _write(root / "workflows/synthetic.PEM", "not-a-real-key\n")
    with pytest.raises(HarnessError) as exc:
        Workspace.open(root)
    assert exc.value.code == "SECRET_FILE_PRESENT"

    cat_with_secret = management.catalog(root)
    assert cat_with_secret["workflows"] == ["workflows/shared-guide.md"]
    assert any(
        issue["kind"] == "workflow" and issue["code"] == "SECRET_FILE_PRESENT" and issue["id"] == "synthetic.PEM"
        for issue in cat_with_secret["issues"]
    )
