from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import stat
from dataclasses import dataclass, replace
from pathlib import Path

import yaml
from .fs_filter import (
    GENERATED_DIRECTORIES,
    GENERATED_FILES,
    GENERATED_FILE_SUFFIXES,
    SECRET_FILE_NAMES,
    SECRET_FILE_SUFFIXES,
    VCS_DIRECTORIES,
    is_secret_filename,
)
from .map_schema import icon_value, architecture_value, architecture_flow_key


MODE_API_VERSION = "asl-wep/v0.4.0"
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
LIFECYCLE_AREAS = ("candidates", "trials", "feedback", "archive")
VIEW_START = "<!-- ASL:CAPABILITY VIEW START -->"
VIEW_END = "<!-- ASL:CAPABILITY VIEW END -->"
SKILL_FRONTMATTER = re.compile(
    r"\A---\r?\n(?P<header>.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL
)


class HarnessError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _DuplicateKeyError(ValueError):
    pass


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_unique_mapping(
    loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False
) -> dict:
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise _DuplicateKeyError(f"duplicate YAML key: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def load_yaml(path: Path) -> dict:
    try:
        value = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)
    except _DuplicateKeyError as error:
        raise HarnessError("DUPLICATE_YAML_KEY", str(error)) from error
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise HarnessError("RESOURCE_INVALID", f"cannot read YAML: {path}") from error
    if not isinstance(value, dict):
        raise HarnessError(
            "RESOURCE_INVALID", f"YAML document must be a mapping: {path}"
        )
    return value


def _safe_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise HarnessError("RESOURCE_INVALID", f"{label} must be a path-safe id")
    return value


def safe_write_path(root: Path, path: Path) -> None:
    """Managed writes never follow linked parents or mutate a shared hardlink."""
    root = root.resolve()
    if not path.is_relative_to(root) or not path.resolve().is_relative_to(root):
        raise HarnessError('PATH_ESCAPE', f'写入路径超出所选工作环境：{path}')
    for current in [path, *path.parents]:
        if current == root:
            break
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if (current.is_symlink() or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or current.is_file() and info.st_nlink > 1):
            raise HarnessError('EDIT_LINKED', f'写入路径包含链接或共享文件，请先本地化：{current}')


def _read_nonempty(path: Path, label: str) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise HarnessError("RESOURCE_INVALID", f"{label} is missing or unreadable") from error
    if not text.strip():
        raise HarnessError("RESOURCE_INVALID", f"{label} cannot be empty")
    return text


def _git_commit(root: Path) -> str:
    try:
        top, commit = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip().splitlines()
        top = Path(top).resolve()
    except (OSError, ValueError, subprocess.CalledProcessError):
        return "uncommitted"
    if not root.is_relative_to(top) or not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        return "uncommitted"
    return commit


def _package_paths(package: Path, ignored_names: frozenset[str] = frozenset()):
    excluded = GENERATED_DIRECTORIES | VCS_DIRECTORIES | ignored_names
    for current, directories, files in os.walk(package):
        # Prune before descending: installed dependencies are never authored package content.
        directories[:] = [name for name in directories if name not in excluded]
        for name in directories:
            yield Path(current) / name
        for name in files:
            if name not in excluded and name not in GENERATED_FILES and not name.endswith(GENERATED_FILE_SUFFIXES):
                yield Path(current) / name


def _package_files(package: Path, environment: Path) -> tuple[Path, ...]:
    files = []
    for path in _package_paths(package):
        if path.is_symlink():
            resolved = path.resolve()
            if not resolved.exists() or not resolved.is_relative_to(environment):
                raise HarnessError(
                    "PATH_ESCAPE", f"package link escapes the Environment: {path}"
                )
        if path.is_file():
            files.append(path)
    return tuple(sorted(files, key=lambda item: item.as_posix()))


def filesystem_path(path: Path) -> Path:
    """Return a Windows extended-length path for real filesystem calls.

    Manifests, receipts, and display keep the normal path; only filesystem
    boundaries use this helper so deep projects still work past MAX_PATH.
    """
    if sys.platform != "win32":
        return path
    text = os.fspath(path)
    if not os.path.isabs(text) or text.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text[2:])
    return Path("\\\\?\\" + text)


def package_fingerprint(package: Path, *, ignored_names: frozenset[str] = frozenset()) -> str:
    digest = hashlib.sha256()
    for path in sorted(_package_paths(package, ignored_names), key=lambda item: item.as_posix()):
        relative = path.relative_to(package)
        actual = filesystem_path(path)
        if actual.is_file():
            digest.update(relative.as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(actual.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _scan_authored_material(root: Path, scan_roots: list[Path] | None = None) -> tuple[str, ...]:
    generated: set[str] = set()
    if scan_roots is None:
        scan_roots = [root / "skills", root / "modes"] + [
            root / directory for directory in LIFECYCLE_AREAS
        ]
        if (root / "workflows").is_dir():
            scan_roots.append(root / "workflows")
    for scan_root in scan_roots:
        entries = [(scan_root.parent, [], [scan_root.name])] if scan_root.is_file() else os.walk(scan_root)
        for current, directories, files in entries:
            current_path = Path(current)
            kept = []
            for directory in directories:
                path = current_path / directory
                if directory in GENERATED_DIRECTORIES:
                    generated.add(path.relative_to(root).as_posix())
                elif directory != ".git":
                    kept.append(directory)
            directories[:] = kept
            for filename in files:
                if is_secret_filename(filename):
                    relative = (current_path / filename).relative_to(root).as_posix()
                    raise HarnessError(
                        "SECRET_FILE_PRESENT",
                        f"secret-bearing file name is not allowed in the Environment: {relative}",
                    )
    return tuple(sorted(generated))


def _workflow_files(directory: Path, environment: Path) -> tuple[Path, ...]:
    if not directory.is_dir():
        return ()
    return _package_files(directory, environment)


@dataclass(frozen=True)
class Skill:
    id: str
    path: Path
    description: str
    requires: tuple[str, ...]
    files: tuple[Path, ...]


@dataclass(frozen=True)
class Mode:
    id: str
    path: Path
    document: str
    skill_roots: tuple[str, ...]
    capabilities: tuple[dict, ...] | None = None
    architecture: dict | None = None
    api_version: str = MODE_API_VERSION
    workflow_files: tuple[Path, ...] = ()


def _read_skill(package: Path, skill_id: str, environment: Path, *, source_text: str | None = None) -> Skill:
    text = _read_nonempty(package / "SKILL.md", f"Skill {skill_id}/SKILL.md")
    try:
        source = source_text if source_text is not None else _read_nonempty(package / "SOURCE.md", f"Skill {skill_id}/SOURCE.md")
    except HarnessError as error:
        raise HarnessError(
            "SKILL_SOURCE_INVALID", f"Skill {skill_id} requires a nonempty SOURCE.md"
        ) from error
    if not re.search(r"(?m)^#[ \t]+Source[ \t]*$", source) or not re.search(
        r"(?m)^-[ \t]+Origin:[ \t]*\S+", source
    ):
        raise HarnessError(
            "SKILL_SOURCE_INVALID",
            f"Skill {skill_id}/SOURCE.md must contain a Source heading and nonempty Origin",
        )
    match = SKILL_FRONTMATTER.match(text)
    if match is None:
        raise HarnessError("SKILL_INVALID", f"Skill {skill_id} has invalid frontmatter")
    try:
        metadata = yaml.load(match.group("header"), Loader=_UniqueKeyLoader)
    except (_DuplicateKeyError, yaml.YAMLError) as error:
        raise HarnessError("SKILL_INVALID", f"Skill {skill_id} has invalid frontmatter") from error
    if (
        not isinstance(metadata, dict)
        or metadata.get("name") != skill_id
        or not isinstance(metadata.get("description"), str)
        or not metadata["description"].strip()
    ):
        raise HarnessError(
            "SKILL_INVALID",
            f"Skill {skill_id} must declare matching name and description",
        )
    package_metadata = metadata.get("metadata")
    asl_metadata = (
        package_metadata.get("asl") if isinstance(package_metadata, dict) else None
    )
    requires = asl_metadata.get("requires", []) if isinstance(asl_metadata, dict) else []
    if asl_metadata is not None and (
        not isinstance(asl_metadata, dict)
        or set(asl_metadata) != {"requires"}
        or not isinstance(requires, list)
        or any(not isinstance(item, str) or not SAFE_ID.fullmatch(item) for item in requires)
        or len(requires) != len(set(requires))
        or skill_id in requires
    ):
        raise HarnessError(
            "SKILL_INVALID",
            f"Skill {skill_id} metadata.asl.requires must contain unique other Skill ids",
        )
    return Skill(
        id=skill_id,
        path=package,
        description=metadata["description"].strip(),
        requires=tuple(requires),
        files=_package_files(package, environment),
    )


def validate_capabilities(value: object, allowed: set[str] | None = None) -> tuple[dict, ...] | None:
    if value is None:
        return None
    titles, assigned = set(), set()
    if not isinstance(value, list):
        raise HarnessError("MODE_INVALID", "能力类别必须是列表")
    for group in value:
        if (not isinstance(group, dict) or not {'title', 'skills'} <= set(group) <= {'title', 'skills', 'icon', 'color'}
                or not isinstance(group["title"], str) or not group["title"].strip()
                or len(group["title"]) > 80 or group["title"].strip() in titles
                or not isinstance(group["skills"], list)):
            raise HarnessError("MODE_INVALID", "类别名称不能为空、重复或超过 80 字")
        titles.add(group["title"].strip())
        if 'color' in group and (not isinstance(group['color'], str) or not re.fullmatch(r'#[a-fA-F0-9]{6}', group['color'])):
            raise HarnessError('MODE_INVALID', '类别颜色需要是 #RRGGBB 格式')
        if 'icon' in group:
            try:
                icon_value(group['icon'])
            except ValueError as error:
                raise HarnessError('MODE_INVALID', str(error)) from error
        for skill in group["skills"]:
            if (not isinstance(skill, str) or not SAFE_ID.fullmatch(skill)
                    or skill in assigned or allowed is not None and skill not in allowed):
                raise HarnessError("MODE_INVALID", "分类只能包含当前模式的技能，且不能重复归类")
            assigned.add(skill)
    return tuple({**g, "title": g["title"].strip(), "skills": list(g["skills"])} for g in value)


def validate_architecture(value, allowed=None):
    try:
        return architecture_value(value, allowed)
    except ValueError as error:
        raise HarnessError('MODE_INVALID', str(error)) from error


def _read_mode(package: Path, mode_id: str, environment: Path | None = None) -> Mode:
    document = _read_nonempty(package / "MODE.md", f"Mode {mode_id}/MODE.md")
    authored = load_yaml(package / "mode.yaml")
    metadata = authored.get("metadata")
    spec = authored.get("spec")
    skills = spec.get("skills") if isinstance(spec, dict) else None
    if (
        set(authored) != {"apiVersion", "kind", "metadata", "spec"}
        or authored.get("apiVersion") != MODE_API_VERSION
        or authored.get("kind") != "ModeProjection"
        or not isinstance(metadata, dict)
        or set(metadata) != {"id"}
        or metadata.get("id") != mode_id
        or not isinstance(spec, dict)
        or not {"skills"} <= set(spec) <= {"skills", "capabilities", "architecture"}
        or not isinstance(skills, list)
        or not skills
        or any(not isinstance(item, str) or not SAFE_ID.fullmatch(item) for item in skills)
        or len(skills) != len(set(skills))
    ):
        if authored.get('apiVersion') != MODE_API_VERSION:
            if authored.get('apiVersion') == 'asl-wep/v0.3.0':
                issue = f'apiVersion：当前只支持 {MODE_API_VERSION}；检测到旧版 asl-wep/v0.3.0，请升级为 {MODE_API_VERSION} 并补充 spec.architecture（或通过 mode.history.restore / mode.import 迁移旧快照）'
            else:
                issue = f'apiVersion：当前只支持 {MODE_API_VERSION}；请核对文件或升级 Mode 定义'
        elif authored.get('kind') != 'ModeProjection':
            issue = 'kind 必须是 ModeProjection'
        elif not isinstance(metadata, dict) or set(metadata) != {'id'} or metadata.get('id') != mode_id:
            issue = f'metadata.id 必须与目录名 {mode_id} 一致，且 metadata 不含其他字段'
        elif not isinstance(spec, dict) or not {'skills'} <= set(spec) <= {'skills', 'capabilities', 'architecture'}:
            issue = 'spec 只接受 skills、capabilities、architecture；skills 为必填项'
        elif set(authored) != {'apiVersion', 'kind', 'metadata', 'spec'}:
            issue = '顶层只接受 apiVersion、kind、metadata、spec'
        else:
            issue = 'spec.skills 必须是非空、无重复的有效技能 ID 列表'
        raise HarnessError('MODE_INVALID', f'{package / "mode.yaml"}：{issue}。可交给 AI 修复后重新检查。')
    if architecture_flow_key(spec.get('architecture')) is None:
        raise HarnessError('MODE_INVALID', f'Mode {mode_id} 的定义必须包含 spec.architecture.shared 与 workflows（或兼容字段 paradigms）')
    return Mode(
        id=mode_id,
        path=package,
        document=document,
        skill_roots=tuple(skills),
        capabilities=validate_capabilities(spec.get("capabilities")),
        architecture=validate_architecture(spec.get('architecture')),
        api_version=authored['apiVersion'],
        workflow_files=_workflow_files(package / "workflows", environment or package.parent.parent),
    )


def _area_names(root: Path) -> tuple[str, ...]:
    return tuple(
        sorted(path.name for path in root.iterdir() if not path.name.startswith("."))
    )


def _read_lifecycle_areas(root: Path) -> dict[str, tuple[str, ...]]:
    areas: dict[str, tuple[str, ...]] = {}
    missing = [directory for directory in LIFECYCLE_AREAS if not (root / directory).is_dir()]
    if missing:
        rendered = ", ".join(f"{directory}/" for directory in missing)
        raise HarnessError(
            "ENVIRONMENT_INVALID", f"Environment requires lifecycle areas: {rendered}"
        )
    for directory in LIFECYCLE_AREAS:
        area = root / directory
        names = _area_names(area)
        areas[directory] = names
        if directory == "candidates":
            for candidate_id in names:
                package = area / candidate_id
                if not package.is_dir():
                    raise HarnessError(
                        "CANDIDATE_INVALID",
                        f"Candidate entry must be a directory: {package}",
                    )
                try:
                    _read_nonempty(
                        package / "SOURCE.md", f"Candidate {candidate_id}/SOURCE.md"
                    )
                except HarnessError as error:
                    raise HarnessError(
                        "CANDIDATE_INVALID",
                        f"Candidate {candidate_id} requires a nonempty SOURCE.md",
                    ) from error
        if directory == "trials":
            for trial_id in names:
                package = area / trial_id
                if not package.is_dir():
                    raise HarnessError(
                        "TRIAL_INVALID", f"Trial entry must be a directory: {package}"
                    )
                try:
                    _read_skill(package, trial_id, root)
                except HarnessError as error:
                    raise HarnessError(
                        "TRIAL_INVALID",
                        f"Trial {trial_id} must be a complete isolated Skill package",
                    ) from error
    return areas


def _read_issue(kind: str, path: Path, error: Exception) -> dict:
    return {"kind": kind, "id": path.name, "path": str(path),
            "code": error.code if isinstance(error, HarnessError) else "RESOURCE_INVALID",
            "message": str(error) if isinstance(error, HarnessError) else "文件无法读取，请检查格式、编码或访问权限"}


def _read_local_path(path: Path) -> None:
    info = path.lstat()
    if path.is_symlink() or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise HarnessError('PATH_ESCAPE', f'只读目录不跟随链接，请先本地化：{path}')


def _read_catalog_entries(root: Path):
    skills, modes, cultivation, issues, generated = {}, {}, {}, [], set()
    for area in ('skills', 'modes', *LIFECYCLE_AREAS):
        directory = root / area
        _read_local_path(directory)
        if not directory.is_dir():
            raise HarnessError('ENVIRONMENT_INVALID', f'Environment requires {area}/')
        names = []
        kind = {'skills': 'skill', 'modes': 'mode', 'candidates': 'candidate', 'trials': 'trial'}.get(area, area)
        for package in sorted(directory.iterdir(), key=lambda item: item.name):
            try:
                _read_local_path(package)
                for path in _package_paths(package):
                    _read_local_path(path)
                # Scan before opening authored text; secret-bearing packages never enter the view.
                generated.update(_scan_authored_material(root, [package]))
                if package.name.startswith('.') and area in LIFECYCLE_AREAS:
                    continue
                if area in ('skills', 'modes', 'candidates', 'trials') and not package.is_dir():
                    raise HarnessError('RESOURCE_INVALID', '条目必须是完整的本地目录')
                if area in ('skills', 'trials'):
                    skill = _read_skill(package, _safe_id(package.name, 'Skill directory name'), root)
                    if area == 'skills':
                        skills[skill.id] = skill
                elif area == 'modes':
                    mode = _read_mode(package, _safe_id(package.name, 'Mode directory name'), root)
                    modes[mode.id] = mode
                elif area == 'candidates':
                    _read_nonempty(package / 'SOURCE.md', f'Candidate {package.name}/SOURCE.md')
                names.append(package.name)
            except (HarnessError, OSError, UnicodeError, TypeError, ValueError, RecursionError) as error:
                issues.append(_read_issue(kind, package, error))
        if area in LIFECYCLE_AREAS:
            cultivation[area] = tuple(names)
    workflows: list[str] = []
    workflows_dir = root / 'workflows'
    if workflows_dir.exists() or workflows_dir.is_symlink():
        try:
            _read_local_path(workflows_dir)
            if not workflows_dir.is_dir():
                raise HarnessError('RESOURCE_INVALID', 'workflows 必须是完整的本地目录')
            for entry in sorted(workflows_dir.iterdir(), key=lambda item: item.name):
                try:
                    _read_local_path(entry)
                    if entry.is_dir():
                        for path in _package_paths(entry):
                            _read_local_path(path)
                    generated.update(_scan_authored_material(root, [entry]))
                    if entry.is_file():
                        if (
                            entry.name not in GENERATED_FILES
                            and not entry.name.endswith(GENERATED_FILE_SUFFIXES)
                            and entry.name not in VCS_DIRECTORIES
                        ):
                            workflows.append(entry.relative_to(root).as_posix())
                    elif entry.is_dir() and entry.name not in (GENERATED_DIRECTORIES | VCS_DIRECTORIES):
                        for item in _package_files(entry, root):
                            workflows.append(item.relative_to(root).as_posix())
                except (HarnessError, OSError, UnicodeError, TypeError, ValueError, RecursionError) as error:
                    issues.append(_read_issue('workflow', entry, error))
        except (HarnessError, OSError, UnicodeError, TypeError, ValueError, RecursionError) as error:
            issues.append(_read_issue('workflow', workflows_dir, error))
    if (not skills or not modes) and not issues:
        raise HarnessError('ENVIRONMENT_INVALID', 'Environment requires formal Skills and Modes')
    return skills, modes, cultivation, tuple(sorted(generated)), issues, tuple(sorted(workflows))


@dataclass(frozen=True)
class Workspace:
    root: Path
    workspace_document: str
    profile: str
    skills: dict[str, Skill]
    modes: dict[str, Mode]
    cultivation: dict[str, tuple[str, ...]]
    warnings: tuple[dict, ...]
    git_commit: str
    issues: tuple[dict, ...] = ()
    workflows: tuple[str, ...] = ()

    @property
    def environment_id(self) -> str:
        return self.root.name

    @classmethod
    def open(cls, root: str | Path, *, mode_id: str | None = None, read_only: bool = False) -> "Workspace":
        resolved = Path(root).resolve()
        if not resolved.is_dir():
            raise HarnessError("ENVIRONMENT_INVALID", f"Environment is missing: {resolved}")
        legacy = [
            path
            for path in (
                resolved / "workspace.yaml",
                resolved / ".asl" / "runs",
            )
            if path.exists()
        ]
        if legacy:
            names = ", ".join(str(path.relative_to(resolved)) for path in legacy)
            raise HarnessError(
                "LEGACY_LAYOUT_PRESENT",
                f"Environment cannot contain legacy active surfaces: {names}",
            )
        if read_only:
            for name in ('WORKSPACE.md', 'PROFILE.md', 'skills', 'modes', *LIFECYCLE_AREAS):
                try:
                    _read_local_path(resolved / name)
                except OSError as error:
                    raise HarnessError('ENVIRONMENT_INVALID', f'Environment requires {name}') from error
        workspace_document = _read_nonempty(resolved / "WORKSPACE.md", "WORKSPACE.md")
        profile = _read_nonempty(resolved / "PROFILE.md", "PROFILE.md")
        skills_root = resolved / "skills"
        modes_root = resolved / "modes"
        if not skills_root.is_dir() or not modes_root.is_dir():
            raise HarnessError(
                "ENVIRONMENT_INVALID", "Environment requires skills/ and modes/ directories"
            )
        skills: dict[str, Skill] = {}
        modes: dict[str, Mode] = {}
        issues = []
        workflows: tuple[str, ...] = ()
        if read_only:
            if mode_id is not None:
                raise HarnessError('ENVIRONMENT_INVALID', '只读目录不接受 Mode 选择；请选择严格的 Mode 读取')
            skills, modes, cultivation, generated, issues, workflows = _read_catalog_entries(resolved)
        elif mode_id is None:
            cultivation = _read_lifecycle_areas(resolved)
            generated = _scan_authored_material(resolved)
            workflows = tuple(
                path.relative_to(resolved).as_posix()
                for path in _workflow_files(resolved / "workflows", resolved)
            )
            for package in sorted(skills_root.iterdir(), key=lambda item: item.name):
                if package.is_dir():
                    skill_id = _safe_id(package.name, "Skill directory name")
                    skills[skill_id] = _read_skill(package, skill_id, resolved)
            for package in sorted(modes_root.iterdir(), key=lambda item: item.name):
                if package.is_dir():
                    identifier = _safe_id(package.name, "Mode directory name")
                    modes[identifier] = _read_mode(package, identifier, resolved)
            if not skills or not modes:
                raise HarnessError("ENVIRONMENT_INVALID", "Environment requires formal Skills and Modes")
        else:
            # Business access validates only the selected subgraph; full audits still use open(root).
            mode_id = _safe_id(mode_id, "Mode id")
            if not (modes_root / mode_id).is_dir():
                raise HarnessError("MODE_NOT_ACTIVE", f"Mode is not active: {mode_id}")
            modes[mode_id] = _read_mode(modes_root / mode_id, mode_id, resolved)
            pending = list(modes[mode_id].skill_roots)
            while pending:
                skill_id = pending.pop(0)
                if skill_id in skills:
                    continue
                if not (skills_root / skill_id).is_dir():
                    raise HarnessError("SKILL_DEPENDENCY_MISSING", f"Selected Mode requires missing Skill: {skill_id}")
                skills[skill_id] = _read_skill(skills_root / skill_id, skill_id, resolved)
                pending.extend(skills[skill_id].requires)
            cultivation = {name: () for name in LIFECYCLE_AREAS}
            generated = _scan_authored_material(
                resolved, [modes[mode_id].path, *(skill.path for skill in skills.values())]
            )

        workspace = cls(
            root=resolved,
            workspace_document=workspace_document,
            profile=profile,
            skills=skills,
            modes=modes,
            cultivation=cultivation,
            warnings=(
                ({"code": "GENERATED_CONTENT_PRESENT", "paths": list(generated)},)
                if generated
                else ()
            ),
            git_commit=_git_commit(resolved),
            workflows=workflows,
        )
        if read_only:
            workspace._isolate_invalid_graph(issues)
        else:
            workspace._validate_graph()
        return replace(workspace, issues=tuple(issues)) if issues else workspace

    def _isolate_invalid_graph(self, issues: list[dict]) -> None:
        # Each Skill is checked once; Modes reuse the surviving graph rather than reopening the library.
        checked: dict[str, HarnessError | None] = {}
        visiting: set[str] = set()

        def visit(skill_id: str) -> None:
            if skill_id in checked:
                if checked[skill_id] is not None:
                    raise checked[skill_id]
                return
            if skill_id in visiting:
                raise HarnessError('SKILL_DEPENDENCY_CYCLE', f'Skill dependency cycle includes: {skill_id}')
            skill = self.skills.get(skill_id)
            if skill is None:
                raise HarnessError('SKILL_DEPENDENCY_MISSING', f'Skill dependency is missing or invalid: {skill_id}')
            visiting.add(skill_id)
            try:
                for required in skill.requires:
                    visit(required)
            except HarnessError as error:
                checked[skill_id] = error
                raise
            else:
                checked[skill_id] = None
            finally:
                visiting.remove(skill_id)

        for skill in tuple(self.skills.values()):
            try:
                visit(skill.id)
            except HarnessError as error:
                issues.append(_read_issue('skill', skill.path, error))
        for skill_id, error in checked.items():
            if error is not None:
                self.skills.pop(skill_id)
        for mode in tuple(self.modes.values()):
            try:
                missing = [item for item in mode.skill_roots if item not in self.skills]
                if missing:
                    raise HarnessError('MODE_SKILL_MISSING', f'Mode {mode.id} references missing or invalid Skills: {", ".join(missing)}')
                allowed = set(self.mode_skill_ids(mode.id))
                validate_capabilities(list(mode.capabilities) if mode.capabilities is not None else None, allowed)
                validate_architecture(mode.architecture, allowed)
            except HarnessError as error:
                issues.append(_read_issue('mode', mode.path, error))
                self.modes.pop(mode.id)

    def _validate_graph(self) -> None:
        for skill in self.skills.values():
            missing = [item for item in skill.requires if item not in self.skills]
            if missing:
                raise HarnessError(
                    "SKILL_DEPENDENCY_MISSING",
                    f"Skill {skill.id} requires missing Skills: {', '.join(missing)}",
                )
        for mode in self.modes.values():
            missing = [item for item in mode.skill_roots if item not in self.skills]
            if missing:
                raise HarnessError(
                    "MODE_SKILL_MISSING",
                    f"Mode {mode.id} references missing Skills: {', '.join(missing)}",
                )

        visiting: list[str] = []
        visited: set[str] = set()

        def visit(skill_id: str) -> None:
            if skill_id in visited:
                return
            if skill_id in visiting:
                cycle = visiting[visiting.index(skill_id) :] + [skill_id]
                raise HarnessError(
                    "SKILL_DEPENDENCY_CYCLE", f"Skill dependency cycle: {' -> '.join(cycle)}"
                )
            visiting.append(skill_id)
            for required in self.skills[skill_id].requires:
                visit(required)
            visiting.pop()
            visited.add(skill_id)

        for skill_id in self.skills:
            visit(skill_id)
        for mode in self.modes.values():
            if mode.capabilities is not None:
                validate_capabilities(list(mode.capabilities), set(self.mode_skill_ids(mode.id)))
            validate_architecture(mode.architecture, set(self.mode_skill_ids(mode.id)))

    def mode_skill_ids(self, mode_id: str) -> tuple[str, ...]:
        mode = self.modes.get(mode_id)
        if mode is None:
            raise HarnessError("MODE_NOT_ACTIVE", f"Mode is not active: {mode_id}")
        ordered: list[str] = []
        seen: set[str] = set()

        def append(skill_id: str) -> None:
            if skill_id in seen:
                return
            seen.add(skill_id)
            ordered.append(skill_id)
            for required in self.skills[skill_id].requires:
                append(required)

        for skill_id in mode.skill_roots:
            append(skill_id)
        return tuple(ordered)

    def source_fingerprint(self, mode_id: str) -> str:
        mode = self.modes.get(mode_id)
        if mode is None:
            raise HarnessError("MODE_NOT_ACTIVE", f"Mode is not active: {mode_id}")
        paths = [self.root / "PROFILE.md", mode.path / "MODE.md", mode.path / "mode.yaml", *mode.workflow_files]
        for skill_id in self.mode_skill_ids(mode_id):
            paths.extend(self.skills[skill_id].files)
        digest = hashlib.sha256()
        for path in sorted(set(paths), key=lambda item: item.relative_to(self.root).as_posix()):
            relative = path.relative_to(self.root).as_posix().encode("utf-8")
            digest.update(relative)
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        return digest.hexdigest()

    def summary(self) -> dict:
        return {
            "environment": str(self.root),
            "environmentId": self.environment_id,
            "gitCommit": self.git_commit,
            "skills": [
                {
                    "id": skill.id,
                    "description": skill.description,
                    "requires": list(skill.requires),
                }
                for skill in self.skills.values()
            ],
            "modes": [
                {
                    "id": mode.id,
                    "document": mode.document,
                    "skills": list(self.mode_skill_ids(mode.id)),
                    "workflowFiles": [
                        path.relative_to(mode.path).as_posix()
                        for path in mode.workflow_files
                    ],
                }
                for mode in self.modes.values()
            ],
            "workflows": list(self.workflows),
            "cultivation": {
                directory: list(names) for directory, names in self.cultivation.items()
            },
            "warnings": list(self.warnings),
            "workspaceViewCurrent": self.workspace_view_current(),
        }

    def state(self) -> dict:
        return {
            "environment": str(self.root),
            "environmentId": self.environment_id,
            "gitCommit": self.git_commit,
            "skillCount": len(self.skills),
            "modeCount": len(self.modes),
            "modes": [
                {"id": mode.id, "skillCount": len(self.mode_skill_ids(mode.id))}
                for mode in self.modes.values()
            ],
            "cultivation": {
                directory: len(names) for directory, names in self.cultivation.items()
            },
            "warnings": list(self.warnings),
            "workspaceViewCurrent": self.workspace_view_current(),
        }

    def render_workspace_view(self) -> str:
        skills = "\n".join(
            f"- `{skill.id}`：{skill.description}" for skill in self.skills.values()
        )
        modes = "\n".join(
            f"- `{mode.id}`：{', '.join(self.mode_skill_ids(mode.id))}"
            for mode in self.modes.values()
        )
        rendered_areas = {
            directory: "、".join(f"`{item}`" for item in names) or "无"
            for directory, names in self.cultivation.items()
        }
        warning_text = (
            "；".join(
                f"{warning['code']}：{', '.join(warning['paths'])}"
                for warning in self.warnings
            )
            or "无"
        )
        return f"""## 当前能力（ASL 自动维护）

### 状态摘要

- 正式业务 Skills：{len(self.skills)}
- 业务 Modes：{len(self.modes)}
- 确定性提醒：{warning_text}

### 正式 Skills

{skills}

### Modes

{modes}

### 培养区

- Candidates：{rendered_areas['candidates']}
- Trials：{rendered_areas['trials']}
- Feedback：{rendered_areas['feedback']}
- Archive：{rendered_areas['archive']}
"""

    def workspace_view_current(self) -> bool:
        text = self.workspace_document
        if text.count(VIEW_START) != 1 or text.count(VIEW_END) != 1:
            return False
        managed = text.split(VIEW_START, 1)[1].split(VIEW_END, 1)[0].strip()
        return managed == self.render_workspace_view().strip()

    def sync_workspace_view(self) -> Path:
        from .sync import environment_write_lock
        with environment_write_lock(self.root):
            return Workspace.open(self.root)._sync_workspace_view()

    def _sync_workspace_view(self) -> Path:
        path = self.root / "WORKSPACE.md"
        safe_write_path(self.root, path)
        text = path.read_text(encoding="utf-8")
        if text.count(VIEW_START) != text.count(VIEW_END) or text.count(VIEW_START) > 1:
            raise HarnessError(
                "WORKSPACE_VIEW_COLLISION", "WORKSPACE.md has invalid ASL capability markers"
            )
        managed = f"{VIEW_START}\n{self.render_workspace_view().strip()}\n{VIEW_END}"
        if VIEW_START in text:
            before, remainder = text.split(VIEW_START, 1)
            _, after = remainder.split(VIEW_END, 1)
            updated = before.rstrip() + "\n\n" + managed + after
        else:
            updated = text.rstrip() + "\n\n" + managed + "\n"
        path.write_text(updated, encoding="utf-8", newline="\n")
        return path
