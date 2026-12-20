"""JS + Python end-to-end regression for P0-1: canvas save preserves workflows, extension fields, and YAML edges."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from asl_harness import commands, management
from asl_harness.workspace import Workspace
from test_mode_only import _environment, _write


def _find_node() -> str | None:
    node = shutil.which("node")
    if node:
        return node
    for candidate in (Path(r"E:\nodejs\node.exe"), Path(r"C:\Program Files\nodejs\node.exe")):
        if candidate.is_file():
            return str(candidate)
    return None


def test_canvas_save_request_roundtrip_preserves_workflows_extensions_and_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    node = _find_node()
    if not node:
        pytest.skip("node executable not found")

    root = _environment(tmp_path)
    # Add two extra skills so we can have 2 workflows with multiple edges + shared skill
    for skill_id in ("alpha", "beta", "gamma"):
        _write(
            root / f"skills/{skill_id}/SKILL.md",
            f"---\nname: {skill_id}\ndescription: Skill {skill_id}\n---\n# {skill_id}\n",
        )
        _write(
            root / f"skills/{skill_id}/SOURCE.md",
            f"# Source\n\n- Origin: https://example.com/{skill_id}\n",
        )

    workflows_arch = {
        "nodes": [{"skill": "alpha", "title": "收集材料"}],
        "shared": ["foundation"],
        "workflows": [
            {
                "id": "core-research",
                "title": "核心调研主链",
                "kind": "core",
                "description": "从材料收集到分析结论的核心主链",
                "entry_criteria": ["具备公开资料来源", "问题范围已确认"],
                "outputs": ["01-evidence.md", "02-report.md"],
                "checkpoints": ["交叉核验一手出处", "复核关键数据"],
                "skills": ["creator", "alpha", "beta"],
                "edges": [
                    {"from": "alpha", "to": "beta", "label": "已核验证据"},
                    {"from": "beta", "to": "creator", "label": "分析结论"},
                    {"from": "creator", "to": "alpha", "label": "补充追问", "condition": "存在事实缺口时"},
                ],
            },
            {
                "id": "fast-brief",
                "title": "快速简报变体",
                "kind": "variant",
                "evolves_from": "core-research",
                "description": "压缩周期时的轻量变体",
                "entry_criteria": "需要在两小时内输出摘要",
                "outputs": "brief.md",
                "checkpoints": "显式标注未验证假设",
                "skills": ["alpha", "gamma"],
                "edges": [
                    {"from": "alpha", "to": "gamma", "label": "原始摘要"},
                    {"from": "gamma", "to": "alpha", "label": "纠偏反馈"},
                ],
            },
        ],
    }

    mode_dir = root / "modes/creator-studio"
    _write(
        mode_dir / "MODE.md",
        "# Creator Studio\n\n## 核心调研主链\n\n```mermaid\nflowchart LR\n  skill_alpha --> skill_beta --> skill_creator\n```\n",
    )
    _write(
        mode_dir / "mode.yaml",
        yaml.safe_dump(
            {
                "apiVersion": "asl-wep/v0.4.0",
                "kind": "ModeProjection",
                "metadata": {"id": "creator-studio"},
                "spec": {
                    "skills": ["foundation", "creator", "alpha", "beta", "gamma"],
                    "architecture": workflows_arch,
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
    )
    Workspace.open(root).sync_workspace_view()

    # Step 1: Read catalog via real Python CLI
    cat = management.catalog(root)
    mode = next(item for item in cat["modes"] if item["id"] == "creator-studio")

    # Step 2: Run real JS packages/asl-canvas/src/graph-model.mjs: normalizeArchitecture -> updateParadigm -> saveRequest
    repo_root = Path(__file__).resolve().parents[1]
    graph_model_url = (repo_root / "packages/asl-canvas/src/graph-model.mjs").as_uri()
    js_script = (
        f"import {{ normalizeArchitecture, updateParadigm, saveRequest, memberIds, rootIds }} from {json.dumps(graph_model_url)};\n"
        "let input = '';\n"
        "for await (const chunk of process.stdin) input += chunk;\n"
        "const { mode, skills } = JSON.parse(input);\n"
        "const roots = rootIds(mode);\n"
        "const draft = normalizeArchitecture(mode.architecture, memberIds(roots, skills));\n"
        "const updated = updateParadigm(draft, 'core-research', { title: '核心调研主链（已修订）' });\n"
        "const req = saveRequest({ mode, draft: updated, roots });\n"
        "process.stdout.write(JSON.stringify(req));\n"
    )
    proc = subprocess.run(
        [node, "--input-type=module", "-e", js_script],
        input=json.dumps({"mode": mode, "skills": cat["skills"]}, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    save_req = json.loads(proc.stdout)

    # Step 3: Submit real saveRequest into real Python CLI `environment.edit`
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(save_req, ensure_ascii=False)))
    exit_code = commands.main(["environment.edit", "--workspace", str(root)])
    cli_output = json.loads(capsys.readouterr().out)
    assert exit_code == 0, cli_output
    assert cli_output["ok"] is True

    # Step 4: Read mode.yaml back from disk and verify zero data loss!
    saved_yaml = yaml.safe_load((mode_dir / "mode.yaml").read_text(encoding="utf-8"))
    saved_arch = saved_yaml["spec"]["architecture"]
    assert "workflows" in saved_arch
    assert "paradigms" not in saved_arch
    assert saved_arch["shared"] == ["foundation"]
    assert len(saved_arch["workflows"]) == 2

    wf0, wf1 = saved_arch["workflows"]
    assert wf0["id"] == "core-research"
    assert wf0["title"] == "核心调研主链（已修订）"
    assert wf0["kind"] == "core"
    assert wf0["entry_criteria"] == ["具备公开资料来源", "问题范围已确认"]
    assert wf0["outputs"] == ["01-evidence.md", "02-report.md"]
    assert wf0["checkpoints"] == ["交叉核验一手出处", "复核关键数据"]
    assert wf0["edges"] == workflows_arch["workflows"][0]["edges"]

    assert wf1["id"] == "fast-brief"
    assert wf1["title"] == "快速简报变体"
    assert wf1["kind"] == "variant"
    assert wf1["evolves_from"] == "core-research"
    assert wf1["entry_criteria"] == "需要在两小时内输出摘要"
    assert wf1["outputs"] == "brief.md"
    assert wf1["checkpoints"] == "显式标注未验证假设"
    assert wf1["edges"] == workflows_arch["workflows"][1]["edges"]
