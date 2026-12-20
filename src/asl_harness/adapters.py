from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from .fs_filter import ignore_generated
from .map_schema import architecture_flow_key, architecture_flows
from .workspace import HarnessError, Workspace, package_fingerprint


MANAGED_START = "<!-- ASL:MODE START -->"
MANAGED_END = "<!-- ASL:MODE END -->"
COPY_MARKER = ".asl-projection.json"
PROJECTION_VERSION = 2
HOST_LAYOUTS = {
    "codex-app": {"skillRoot": ".agents/skills", "instructionFile": "AGENTS.md"},
    "claude-code": {"skillRoot": ".claude/skills", "instructionFile": "CLAUDE.md"},
    "deepseek-harness": {"skillRoot": ".dsh/skills", "instructionFile": "AGENTS.md"},
}
HOST_DISPLAY_NAMES = {
    "codex-app": "Codex App",
    "claude-code": "Claude Code",
    "deepseek-harness": "DeepSeek Harness",
}
RUNTIME_REQUIREMENTS = re.compile(
    r"(?mi)^(?:##[ \t]+(?:运行依赖|环境检查|Runtime (?:dependencies|requirements))\b|-[ \t]+Runtime dependencies:)"
)


def runtime_requirement_files(skill_path: Path) -> list[Path]:
    return [skill_path / name for name in ("SKILL.md", "SOURCE.md")
            if RUNTIME_REQUIREMENTS.search((skill_path / name).read_text(encoding="utf-8"))]


def _layout(host_id: str) -> dict[str, str]:
    layout = HOST_LAYOUTS.get(host_id)
    if layout is None:
        raise HarnessError("HOST_UNSUPPORTED", f"unsupported Host adapter: {host_id}")
    return layout


def _contained(project: Path, relative: str) -> Path:
    authored = Path(relative)
    if authored.is_absolute() or ".." in authored.parts:
        raise HarnessError("PATH_ESCAPE", f"Host path escapes the project: {relative}")
    return project / authored


def _manifest_path(project: Path, host_id: str) -> Path:
    return project / ".asl" / "host-projections" / host_id / "current.json"


def _read_manifest(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise HarnessError(
            "HOST_PROJECTION_INVALID", f"Host projection manifest is unreadable: {path}"
        ) from error
    if not isinstance(value, dict):
        raise HarnessError("HOST_PROJECTION_INVALID", "Host projection manifest is invalid")
    return value


def _is_junction(path: Path) -> bool:
    if sys.platform != "win32" or path.is_symlink():
        return False
    try:
        return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except (AttributeError, FileNotFoundError, OSError):
        return False


def _exists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _copy_marker(path: Path) -> dict | None:
    marker = path / COPY_MARKER
    try:
        value = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _managed_target_matches(project: Path, item: dict, environment: Path) -> bool:
    relative = item.get("nativePath")
    skill_id = item.get("skill")
    projection = item.get("projection")
    if not isinstance(relative, str) or not isinstance(skill_id, str):
        raise HarnessError("HOST_PROJECTION_INVALID", "Host projection entry is invalid")
    target = _contained(project, relative)
    if not _exists(target):
        return True
    source = environment / "skills" / skill_id
    marker = _copy_marker(target) if target.is_dir() else None
    if (
        projection == "copy" and marker is not None
        and marker.get("environment") == str(environment) and marker.get("skill") == skill_id
        and package_fingerprint(target, ignored_names=frozenset({COPY_MARKER}))
        != item.get("sourceFingerprint")
    ):
        raise HarnessError("HOST_PROJECTION_MODIFIED", f"projected copy was modified; preserve or reconcile it before refreshing: {target}")
    return bool(
        projection == "link" and target.is_symlink() and target.resolve() == source.resolve()
        or projection == "junction"
        and _is_junction(target)
        and target.resolve() == source.resolve()
        or projection == "copy"
        and marker is not None
        and marker.get("environment") == str(environment)
        and marker.get("skill") == skill_id
    )


def _write_copy_marker(
    target: Path, workspace: Workspace, mode_id: str, skill_id: str, fingerprint: str
) -> None:
    value = {
        "environment": str(workspace.root),
        "mode": mode_id,
        "skill": skill_id,
        "skillFingerprint": fingerprint,
    }
    (target / COPY_MARKER).write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n",
        encoding="utf-8",
    )


def _project_skill(
    workspace: Workspace,
    project: Path,
    mode_id: str,
    host_id: str,
    skill_id: str,
    fingerprint: str,
) -> dict:
    layout = _layout(host_id)
    relative = f"{layout['skillRoot']}/{skill_id}"
    target = _contained(project, relative)
    if _exists(target):
        raise HarnessError(
            "HOST_PROJECTION_COLLISION", f"Host Skill path already exists: {target}"
        )
    source = workspace.skills[skill_id].path
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        target.symlink_to(source, target_is_directory=True)
        projection = "link"
    except OSError:
        projection = "copy"
        if sys.platform == "win32":
            result = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(target), str(source)],
                capture_output=True,
            )
            if result.returncode == 0 and _is_junction(target):
                projection = "junction"
        if projection == "copy":
            shutil.copytree(
                source, target, symlinks=False, ignore=ignore_generated
            )
            _write_copy_marker(target, workspace, mode_id, skill_id, fingerprint)
    return {
        "skill": skill_id,
        "nativePath": relative,
        "projection": projection,
        "sourceFingerprint": fingerprint,
    }


def _mode_instructions(workspace: Workspace, mode_id: str) -> str:
    mode = workspace.modes[mode_id]
    if MANAGED_START in workspace.profile or MANAGED_END in workspace.profile:
        raise HarnessError("HOST_INSTRUCTION_COLLISION", "PROFILE.md contains ASL markers")
    if MANAGED_START in mode.document or MANAGED_END in mode.document:
        raise HarnessError("HOST_INSTRUCTION_COLLISION", "MODE.md contains ASL markers")
    architecture = mode.architecture or {}
    authored_diagram = re.search(r'(?im)^[ \t>]*(?:`{3,}|~{3,})[ \t]*mermaid\b', mode.document)
    flow_key = architecture_flow_key(architecture)
    patterns = []
    for item in architecture_flows(architecture):
        relations = '' if authored_diagram else '\n'.join(f"- {edge['from']} → {edge['to']}：{edge['label']}" for edge in item['edges'])
        meta_lines = []
        if item.get('kind'):
            meta_lines.append(f"类型：{item['kind']}")
        if item.get('evolves_from'):
            meta_lines.append(f"演化自：{item['evolves_from']}")
        for label, field in (('适用入口', 'entry_criteria'), ('阶段产物', 'outputs'), ('质量检查点', 'checkpoints')):
            val = item.get(field)
            if isinstance(val, list):
                meta_lines.append(f"{label}：{'；'.join(val)}")
            elif isinstance(val, str):
                meta_lines.append(f"{label}：{val}")
        meta_block = ('\n' + '\n'.join(meta_lines) + '\n') if meta_lines else '\n'
        patterns.append(f"#### {item['title']}\n\n{item['description']}{meta_block}\n技能：{', '.join(item['skills'])}\n{relations}")
    workflow_docs = [path.relative_to(mode.path).as_posix() for path in mode.workflow_files]
    workflow_docs_block = (
        f"\n\nMode 内补充工作流文档（位于 `modes/{mode_id}/workflows/`）："
        + "、".join(f"`{doc}`" for doc in workflow_docs)
    ) if workflow_docs else ''
    architecture_text = ('### Workflows\n\n支持在同一 Mode 下按场景选择并逐步培养多条具名可选 Workflow（从核心主链自然生长出分支与变体）；不把所有任务锁死进单一线性管道，也不在 Harness 中引入第二调度器。\n\n'
        + '\n\n'.join(patterns) + '\n\n通用能力（各 Workflow 按需使用）：' + ', '.join(architecture.get('shared', [])) + workflow_docs_block) if flow_key is not None else workflow_docs_block.lstrip()
    if MANAGED_START in architecture_text or MANAGED_END in architecture_text:
        raise HarnessError('HOST_INSTRUCTION_COLLISION', 'Mode architecture contains ASL markers')
    return f"""## ASL current Mode: {mode_id}

Environment truth: `{workspace.root}`

### Compact Profile

{workspace.profile.strip()}

### Mode boundary

{mode.document.strip()}

{architecture_text}

### Hard rules

1. This Mode is a working environment and Skill subgraph that supports multiple named, optional, cultivatable Workflows (growing variants and branches from a core flow as needed). Never force every task into a single rigid linear pipeline, and never introduce a second execution scheduler.
2. Choose projected Skills dynamically from the user's Goal and current context. Reading scope and methods belong to the selected Skill and the Host's judgment, not a Harness-wide loading rule. Harness does not rewrite conflicting business Skill rules.
3. Skills remain complete local packages. Follow their runtime dependency notes and use this Host's native tools, MCP, login, permission, and plugin mechanisms; existing Host tools need no extra Skill wrapper. A user-directed Skill source may be integrated directly after checking relevant provenance and requirements; Candidate and Trial are only for concrete uncertainty.
4. Keep task outputs in the user's chosen project or output location, following the relevant Skill's temporary-storage rules. No directory named Case is required. Do not automatically turn task materials into long-term Skills or Profile content.
5. Record durable feedback only when the user clearly evaluates, corrects, or states a preference. Do not infer it from silence, timing, clicks, or other ambiguous behavior.
6. Do not infer durable Environment changes from ordinary work. When the user explicitly asks to add or change a long-term capability, use the Harness system maintenance path from the current Mode, change the smallest fitting truth, run deterministic validation, and leave a reviewable Git diff.
   Mode organization does not authorize changing Skill content. Before modifying Skill instructions, scripts, references or assets, explain the exact files, changes and impact and obtain explicit user confirmation in this Host. Then use the same CLI write gate.
7. High-impact deletion, publication, payment, login, private-data access, messages, or external writes still require the current Host's native user-authorization boundary. Mode selection never grants that authority.

The current Host is the only executor. ASL Harness validates and projects this Mode and its declarative Workflows; it does not route Skills, run a graph, or maintain a second Agent loop.
"""


def _instruction_fingerprint(block: str) -> str:
    return hashlib.sha256(block.strip().encode("utf-8")).hexdigest()


def _render_managed_block(existing: str, block: str, path: Path) -> str:
    if (
        existing.count(MANAGED_START) != existing.count(MANAGED_END)
        or existing.count(MANAGED_START) > 1
    ):
        raise HarnessError(
            "HOST_INSTRUCTION_COLLISION", f"managed instruction markers are invalid: {path}"
        )
    managed = f"{MANAGED_START}\n{block.strip()}\n{MANAGED_END}"
    if MANAGED_START in existing:
        before, remainder = existing.split(MANAGED_START, 1)
        _, after = remainder.split(MANAGED_END, 1)
        return before.rstrip() + ("\n\n" if before.strip() else "") + managed + after
    return existing.rstrip() + ("\n\n" if existing.strip() else "") + managed + "\n"


def _write_bytes_atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    try:
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _replace_managed_block(path: Path, block: str) -> None:
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    updated = _render_managed_block(existing, block, path)
    _write_bytes_atomic(path, updated.encode("utf-8"))


def _restore_file(path: Path, content: bytes | None) -> None:
    if content is None:
        if path.exists():
            path.unlink()
        return
    _write_bytes_atomic(path, content)


def _remove_projection_path(path: Path) -> None:
    if path.is_symlink():
        path.unlink()
    elif _is_junction(path):
        path.rmdir()
    elif path.is_dir():
        shutil.rmtree(path)
    elif _exists(path):
        path.unlink()


def project_mode(
    workspace: Workspace, project_root: str | Path, mode_id: str, *, host_id: str
) -> dict:
    project = Path(project_root).resolve()
    layout = _layout(host_id)
    if mode_id not in workspace.modes:
        raise HarnessError("MODE_NOT_ACTIVE", f"Mode is not active: {mode_id}")
    project.mkdir(parents=True, exist_ok=True)
    manifest_path = _manifest_path(project, host_id)
    old_manifest = _read_manifest(manifest_path)
    if old_manifest is not None and old_manifest.get("environment") != str(workspace.root):
        raise HarnessError(
            "HOST_PROJECTION_COLLISION",
            "Host project is already managed by a different ASL Environment",
        )
    fingerprint = workspace.source_fingerprint(mode_id)
    instruction = _contained(project, layout["instructionFile"])
    block = _mode_instructions(workspace, mode_id)
    existing_instruction = instruction.read_bytes() if instruction.is_file() else None
    if old_manifest is not None:
        current_text = existing_instruction.decode('utf-8') if existing_instruction else ''
        if current_text.count(MANAGED_START) != 1 or current_text.count(MANAGED_END) != 1:
            raise HarnessError('HOST_PROJECTION_MODIFIED', 'ASL 配置说明已改变，请先保留并处理本地修改')
        current_block = current_text.split(MANAGED_START, 1)[1].split(MANAGED_END, 1)[0]
        if _instruction_fingerprint(current_block) != old_manifest.get('instructionFingerprint'):
            raise HarnessError('HOST_PROJECTION_MODIFIED', 'ASL 配置说明已改变，请先保留并处理本地修改')
    _render_managed_block(
        existing_instruction.decode("utf-8") if existing_instruction is not None else "",
        block,
        instruction,
    )
    existing_manifest = manifest_path.read_bytes() if manifest_path.is_file() else None
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    old_items = [] if old_manifest is None else old_manifest.get("skillProjections")
    if not isinstance(old_items, list) or any(not isinstance(item, dict) for item in old_items):
        raise HarnessError("HOST_PROJECTION_INVALID", "Host projection manifest is invalid")
    old_paths = {item.get("nativePath") for item in old_items}
    for item in old_items:
        if not _managed_target_matches(project, item, workspace.root):
            raise HarnessError(
                "HOST_PROJECTION_COLLISION",
                "an existing Host projection is no longer owned by ASL",
            )

    with tempfile.TemporaryDirectory(prefix=".asl-project-", dir=project) as temporary:
        transaction = Path(temporary)
        staged_project = transaction
        backup = transaction / "previous"
        projections = [
            _project_skill(
                workspace,
                staged_project,
                mode_id,
                host_id,
                skill_id,
                package_fingerprint(workspace.skills[skill_id].path),
            )
            for skill_id in workspace.mode_skill_ids(mode_id)
        ]
        for item in projections:
            relative = item["nativePath"]
            target = _contained(project, relative)
            if _exists(target) and relative not in old_paths:
                raise HarnessError(
                    "HOST_PROJECTION_COLLISION", f"Host Skill path already exists: {target}"
                )

        manifest = {
            "version": PROJECTION_VERSION,
            "operation": "mode.export",
            "environment": str(workspace.root),
            "environmentCommit": workspace.git_commit,
            "sourceFingerprint": fingerprint,
            "instructionFingerprint": _instruction_fingerprint(block),
            "mode": mode_id,
            "hostId": host_id,
            "skillProjections": projections,
            "managedSurfaces": [layout["instructionFile"]],
        }
        moved_old: list[tuple[Path, Path]] = []
        installed: list[Path] = []
        try:
            for item in old_items:
                target = _contained(project, item["nativePath"])
                if not _exists(target):
                    continue
                saved = _contained(backup, item["nativePath"])
                saved.parent.mkdir(parents=True, exist_ok=True)
                target.rename(saved)
                moved_old.append((saved, target))
            for item in projections:
                staged = _contained(staged_project, item["nativePath"])
                target = _contained(project, item["nativePath"])
                target.parent.mkdir(parents=True, exist_ok=True)
                staged.rename(target)
                installed.append(target)
            _replace_managed_block(instruction, block)
            _write_bytes_atomic(
                manifest_path,
                (
                    json.dumps(
                        manifest,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                ).encode("utf-8"),
            )
        except BaseException:
            for target in reversed(installed):
                _remove_projection_path(target)
            for saved, target in reversed(moved_old):
                target.parent.mkdir(parents=True, exist_ok=True)
                saved.rename(target)
            _restore_file(instruction, existing_instruction)
            _restore_file(manifest_path, existing_manifest)
            raise
    return manifest


def verify_mode_projection(
    workspace: Workspace, project_root: str | Path, mode_id: str, *, host_id: str
) -> list[str]:
    project = Path(project_root).resolve()
    layout = _layout(host_id)
    if mode_id not in workspace.modes:
        raise HarnessError("MODE_NOT_ACTIVE", f"Mode is not active: {mode_id}")
    manifest = _read_manifest(_manifest_path(project, host_id))
    expected_keys = {
        "version",
        "operation",
        "environment",
        "environmentCommit",
        "sourceFingerprint",
        "instructionFingerprint",
        "mode",
        "hostId",
        "skillProjections",
        "managedSurfaces",
    }
    if (
        manifest is None
        or set(manifest) != expected_keys
        or manifest.get("version") != PROJECTION_VERSION
        or manifest.get("operation") != "mode.export"
        or manifest.get("environment") != str(workspace.root)
        or manifest.get("mode") != mode_id
        or manifest.get("hostId") != host_id
        or manifest.get("managedSurfaces") != [layout["instructionFile"]]
    ):
        raise HarnessError("HOST_PROJECTION_INVALID", "Host projection manifest is invalid")
    skill_ids = workspace.mode_skill_ids(mode_id)
    projections = manifest.get("skillProjections")
    if not isinstance(projections, list) or len(projections) != len(skill_ids):
        raise HarnessError("HOST_PROJECTION_INVALID", "Host projection manifest is invalid")
    for item, skill_id in zip(projections, skill_ids, strict=True):
        expected_path = f"{layout['skillRoot']}/{skill_id}"
        if (
            not isinstance(item, dict)
            or set(item)
            != {"skill", "nativePath", "projection", "sourceFingerprint"}
            or item.get("skill") != skill_id
            or item.get("nativePath") != expected_path
            or item.get("projection") not in {"link", "junction", "copy"}
            or not isinstance(item.get("sourceFingerprint"), str)
            or len(item["sourceFingerprint"]) != 64
        ):
            raise HarnessError("HOST_PROJECTION_INVALID", "Host projection entry is invalid")
        target = _contained(project, expected_path)
        source = workspace.skills[skill_id].path
        marker = _copy_marker(target) if target.is_dir() and not _is_junction(target) else None
        complete = (
            item["projection"] == "link"
            and target.is_symlink()
            and target.resolve() == source.resolve()
            or item["projection"] == "junction"
            and _is_junction(target)
            and target.resolve() == source.resolve()
            or item["projection"] == "copy"
            and marker is not None
            and marker.get("environment") == str(workspace.root)
            and marker.get("skill") == skill_id
            and marker.get("skillFingerprint") == item["sourceFingerprint"]
            and package_fingerprint(
                target, ignored_names=frozenset({COPY_MARKER})
            )
            == item["sourceFingerprint"]
        ) and (target / "SKILL.md").is_file()
        if not complete:
            raise HarnessError(
                "HOST_PROJECTION_INVALID", f"projected Skill is incomplete: {skill_id}"
            )
    instruction = _contained(project, layout["instructionFile"])
    try:
        text = instruction.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise HarnessError("HOST_PROJECTION_INVALID", "Host instructions are missing") from error
    if text.count(MANAGED_START) != 1 or text.count(MANAGED_END) != 1:
        raise HarnessError("HOST_PROJECTION_INVALID", "Host instructions are incomplete")
    managed = text.split(MANAGED_START, 1)[1].split(MANAGED_END, 1)[0]
    if _instruction_fingerprint(managed) != manifest["instructionFingerprint"]:
        raise HarnessError("HOST_PROJECTION_INVALID", "Host instructions were modified")

    warnings = []
    if manifest["sourceFingerprint"] != workspace.source_fingerprint(mode_id):
        warnings.append("Environment content changed after projection; run host.project again.")
    return warnings


def activation_report(
    workspace: Workspace, project_root: str | Path, mode_id: str, *, host_id: str
) -> dict:
    project = Path(project_root).resolve()
    layout = _layout(host_id)
    runtime_skills = []
    for skill_id in workspace.mode_skill_ids(mode_id):
        if runtime_requirement_files(workspace.skills[skill_id].path):
            runtime_skills.append(skill_id)

    next_steps = [f"Open {project} in {HOST_DISPLAY_NAMES[host_id]}."]
    if runtime_skills:
        next_steps.append(
            "Read runtime dependency notes in: " + ", ".join(runtime_skills) + "."
        )
    if host_id in {"codex-app", "claude-code"}:
        hook_integration = "asl-environment-host-plugin"
        hook_activation = "install-or-enable-in-host"
        next_steps.append(
            "Install or enable the asl-environment-host plugin for automatic checks; "
            "the Mode itself is already usable without Hooks."
        )
    elif host_id == "deepseek-harness":
        hook_integration = "@deepseek-ai/dsh-hooks-codex"
        hook_activation = "included-by-deepseek-preset-export"
        next_steps.append(
            "For automatic checks, export this Mode as a DeepSeek Agent Preset; "
            "the preset includes the official Cordis Hook bridge."
        )
    else:
        hook_integration = None
        hook_activation = "unsupported"
        next_steps.append("Automatic ASL Hooks are not integrated for this Host; use manual CLI checks when needed.")

    return {
        "hostId": host_id,
        "openProject": str(project),
        "instructionFile": layout["instructionFile"],
        "skillRoot": layout["skillRoot"],
        "runtimeRequirementSkills": runtime_skills,
        "hookIntegration": hook_integration,
        "hookActivation": hook_activation,
        "nextSteps": next_steps,
    }
