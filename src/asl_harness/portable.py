"""Portable Mode snapshots: Agent Plugins layout, no installer or agent runtime.

Format: https://agent-plugins.org/specification (v1.0.0).
Design reference: Hermes plugin_packs.py (preview, no credentials or consent).
This is an ASL snapshot reader/writer, not a general Agent Plugins runtime.
"""
from __future__ import annotations

import hashlib
import json
import difflib
import os
import re
import shutil
import stat
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import replace as replace_record
from pathlib import Path, PurePosixPath

import yaml

from .dependencies import describe_dependencies
from .map_schema import architecture_flow_key, scaffold_v04_architecture
from .sync import _git_status, _replace_package, _rollback_paths, environment_write_lock, _environment_fingerprints, _require_unchanged
from .workspace import (
    GENERATED_DIRECTORIES,
    LIFECYCLE_AREAS,
    MODE_API_VERSION,
    SAFE_ID,
    HarnessError,
    Workspace,
    _read_skill,
    _safe_id,
    load_yaml,
    package_fingerprint,
    safe_write_path,
    _package_paths,
)

NAMESPACE = "io.github.qihangzhang-272.asl"
SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
OMIT = GENERATED_DIRECTORIES | {".git", ".venv", "venv", ".asl"}
MAX_BYTES = 512 * 1024 * 1024
MAX_FILES = 10000
DEPENDENCY_NAMES = {"package.json", "package-lock.json", "pnpm-lock.yaml", "pyproject.toml", "requirements.txt", "uv.lock", "mcp.json", ".mcp.json", "plugin.json", "plugin.yaml"}
SECRET_NAMES = {".env", "credentials.json", "credentials.yaml", ".credentials.yaml", "auth.json", "id_rsa", "id_ed25519"}
LOCAL_PATH = re.compile(r"(?:(?<![A-Za-z0-9])[A-Za-z]:[\\/]|/(?:Users|home)/[^/\s]+/)")
SECRET_LITERAL = re.compile(r'''(?im)["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|client[_-]?secret)["']?\s*[:=]\s*["']([^\r\n"']+)["']''')
PLUGIN_NAME = re.compile(r"(?!.*(?:--|\.\.))[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\Z")


def _fail(message: str) -> None:
    raise HarnessError("PACK_INVALID", message)


def _safe_path(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or "\\" in name or ":" in name
            or any(part in {"", ".", ".."} or part.endswith((" ", "."))
                   or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part)
                   for part in name.split("/"))):
        _fail(f"unsafe package path: {name}")
    return path


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unique_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            _fail(f"duplicate JSON key in manifest: {key}")
        result[key] = value
    return result


def _validate_manifest(manifest: object) -> None:
    if not isinstance(manifest, dict):
        _fail("manifest must be an object")
    name = manifest.get("name")
    if not isinstance(name, str) or not 1 <= len(name) <= 64 or not PLUGIN_NAME.fullmatch(name):
        _fail("invalid plugin manifest name")
    for key in ("version", "description", "homepage", "repository", "license"):
        if key in manifest and not isinstance(manifest[key], str):
            _fail(f"invalid plugin manifest {key}")
    if "author" in manifest and (not isinstance(manifest["author"], dict)
            or not set(manifest["author"]) <= {"name", "email", "url"}
            or any(not isinstance(value, str) for value in manifest["author"].values())):
        _fail("invalid plugin manifest author")
    if "keywords" in manifest and (not isinstance(manifest["keywords"], list)
            or any(not isinstance(value, str) for value in manifest["keywords"])):
        _fail("invalid plugin manifest keywords")


def _content_digest(files: dict[str, bytes]) -> str:
    return _digest(json.dumps({name: _digest(data) for name, data in sorted(files.items())}, sort_keys=True).encode())


def _review(files: dict[str, bytes]) -> dict:
    local = []
    dependencies = []
    for name, data in files.items():
        path = _safe_path(name)
        lower = path.name.lower()
        if (lower in SECRET_NAMES or lower.startswith(".env.") and lower != ".env.example"
                or path.suffix.lower() in {".key", ".pem", ".p12", ".pfx"}):
            _fail(f"secret-bearing file cannot be shared: {name}")
        if lower in DEPENDENCY_NAMES:
            dependencies.append(name)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if "-----BEGIN " in text and "PRIVATE KEY-----" in text:
            _fail(f"private key cannot be shared: {name}")
        for match in SECRET_LITERAL.finditer(text):
            value = match.group(1).strip()
            # Test fixtures often use literal provider-key / test-key placeholders.
            # Keep test files intact; this is not a blanket exemption for test secrets.
            test_placeholder = bool(re.search(r"(?:\.test\.[cm]?[jt]s|^test_.*\.py)$", path.name)
                                    and re.fullmatch(r"(?:[a-z]{1,20}-key|test|fake|dummy|mock)", value))
            if value and not (test_placeholder or value.startswith(("${", "<")) or value.lower() in {"example", "placeholder", "your-api-key", "your_api_key"}):
                _fail(f"possible secret literal; replace with a documented placeholder before sharing: {name}")
        if LOCAL_PATH.search(text):
            local.append(name)
    return {"localReferences": sorted(local), "dependencyFiles": sorted(dependencies),
            "dependencyDetails": describe_dependencies(files),
            "runtimeStatus": "not-checked", "warnings": [
                "Import transfers content only; it does not install dependencies, grant permissions, or activate MCP/Plugins.",
                "Secret checks are heuristic, not a confidentiality certificate. Review selected content before sharing.",
            ]}


def _read_tree(root: Path) -> dict[str, bytes]:
    files = {}
    total = 0
    for current, directories, names in os.walk(root, followlinks=False):
        for name in [*directories, *names]:
            path = Path(current) / name
            if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                _fail(f"linked package path must be localized before sharing: {path.relative_to(root)}")
        for name in names:
            path = Path(current) / name
            relative = path.relative_to(root).as_posix()
            _safe_path(relative)
            total += path.stat().st_size
            if len(files) >= MAX_FILES or total > MAX_BYTES:
                _fail("package exceeds 10000 files or 512 MiB")
            files[relative] = path.read_bytes()
    if len({name.casefold() for name in files}) != len(files):
        _fail("case-insensitive package path collision")
    return files


def _read_package(source: Path) -> dict[str, bytes]:
    if source.is_dir():
        return _read_tree(source)
    try:
        with zipfile.ZipFile(source) as archive:
            entries = [entry for entry in archive.infolist() if not entry.is_dir()]
            if len(entries) > MAX_FILES or sum(entry.file_size for entry in entries) > MAX_BYTES:
                _fail("package exceeds 10000 files or 512 MiB")
            seen = set()
            for entry in entries:
                _safe_path(entry.filename)
                if entry.filename.casefold() in seen or stat.S_ISLNK(entry.external_attr >> 16):
                    _fail("duplicate or linked ZIP entry")
                seen.add(entry.filename.casefold())
            return {entry.filename: archive.read(entry) for entry in entries}
    except zipfile.BadZipFile as error:
        raise HarnessError("PACK_INVALID", "not a valid ZIP package") from error


def _write_files(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        target = root / _safe_path(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def export_pack(source: str | Path, mode_id: str, output: str | Path, *, include_profile: bool = False, check: bool = False) -> dict:
    workspace = Workspace.open(source, mode_id=mode_id)
    target = Path(output).resolve()
    if target.exists() or target.is_relative_to(workspace.root):
        _fail("export needs a new path outside the source Environment")
    files = {}
    excluded = []
    executable = []
    total = 0
    packages = [(workspace.skills[skill_id].path, f'skills/{skill_id}')
                for skill_id in workspace.mode_skill_ids(mode_id)]
    packages.append((workspace.modes[mode_id].path, f'{NAMESPACE}/modes/{mode_id}'))
    for root, prefix in packages:
        if root.is_symlink() or getattr(root, "is_junction", lambda: False)():
            _fail(f"linked package must be localized before export: {root}")
        # Traverse source once; generated dependencies are not authored package content.
        for current, directories, names in os.walk(root, followlinks=False):
            for name in list(directories):
                if name in OMIT:
                    excluded.append((Path(current) / name).relative_to(workspace.root).as_posix())
                    directories.remove(name)
            for name in [*directories, *names]:
                path = Path(current) / name
                if path.is_symlink() or getattr(path, "is_junction", lambda: False)() or not path.resolve().is_relative_to(root.resolve()):
                    _fail(f"linked package asset must be localized before export: {path}")
            for name in names:
                path = Path(current) / name
                if path.suffix in {".pyc", ".pyo"}:
                    excluded.append(path.relative_to(workspace.root).as_posix())
                    continue
                relative = f'{prefix}/{path.relative_to(root).as_posix()}'
                total += path.stat().st_size
                if len(files) >= MAX_FILES or total > MAX_BYTES:
                    _fail("package exceeds 10000 files or 512 MiB")
                files[relative] = path.read_bytes()
                if path.stat().st_mode & 0o111:
                    executable.append(relative)
    if include_profile:
        files[f"{NAMESPACE}/PROFILE.md"] = (workspace.root / "PROFILE.md").read_bytes()
    # Repository notices travel once with the snapshot, never mutate every Skill.
    notices = workspace.modes[mode_id].path / 'notices'
    for path in [*(notices.iterdir() if notices.is_dir() else []), *workspace.root.iterdir()]:
        if path.is_file() and re.match(r'(?i)^(license|copying|notice)(\.|$)', path.name):
            if path.is_symlink() or not path.resolve().is_relative_to(workspace.root):
                _fail('repository notice cannot reference outside the environment')
            files.setdefault(f'{NAMESPACE}/notices/{path.name}', path.read_bytes())
    if len(files) > MAX_FILES or sum(map(len, files.values())) > MAX_BYTES:
        _fail("package exceeds 10000 files or 512 MiB")
    report = _review(files)
    name = mode_id.lower().replace("_", "-")
    if len(name) > 64 or not PLUGIN_NAME.fullmatch(name):
        _fail("Mode id cannot form a valid Agent Plugins package name")
    manifest = {"$schema": SCHEMA, "name": name, "extensions": {NAMESPACE: {
        "formatVersion": 1, "mode": mode_id,
        "files": {name: _digest(data) for name, data in sorted(files.items())},
        "executableFiles": sorted(executable),
    }}}
    files["plugin.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()
    result = {"operation": "mode.export", "mode": mode_id, "output": str(target), "check": check,
              "contentDigest": _content_digest(files), "files": sorted(files),
              "includedProfile": include_profile, "excluded": sorted(excluded), **report}
    if not check:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".asl-pack-", dir=target.parent) as temporary:
            staged = Path(temporary) / "incoming"
            if target.suffix.lower() == ".zip":
                with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for name, data in sorted(files.items()):
                        entry = zipfile.ZipInfo(name)
                        entry.create_system = 3
                        entry.external_attr = (stat.S_IFREG | (0o755 if name in executable else 0o644)) << 16
                        archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
            else:
                staged.mkdir()
                _write_files(staged, files)
                for name in executable:
                    (staged / name).chmod(0o755)
            staged.rename(target)
    return result


def _upgrade_legacy_v03_mode_in_temp(root: Path, mode_id: str) -> dict | None:
    """Upgrade a temporary unpacked v0.3 Mode snapshot to a valid v0.4 scaffold without mutating source."""
    mode_yaml = root / 'modes' / mode_id / 'mode.yaml'
    if not mode_yaml.is_file():
        return None
    authored = load_yaml(mode_yaml)
    if authored.get('apiVersion') != 'asl-wep/v0.3.0':
        return None
    metadata = authored.get('metadata')
    spec = authored.get('spec')
    skills_list = spec.get('skills') if isinstance(spec, dict) else None
    if (
        set(authored) != {'apiVersion', 'kind', 'metadata', 'spec'}
        or authored.get('kind') != 'ModeProjection'
        or not isinstance(metadata, dict)
        or set(metadata) != {'id'}
        or metadata.get('id') != mode_id
        or not isinstance(spec, dict)
        or not {'skills'} <= set(spec) <= {'skills', 'capabilities', 'architecture'}
        or not isinstance(skills_list, list)
        or not skills_list
        or any(not isinstance(item, str) or not SAFE_ID.fullmatch(item) for item in skills_list)
        or len(skills_list) != len(set(skills_list))
    ):
        return None
    skills_root = root / 'skills'
    if not skills_root.is_dir():
        return None
    loaded_skills = {}
    for package in sorted(skills_root.iterdir(), key=lambda item: item.name):
        if package.is_dir():
            sid = _safe_id(package.name, 'Skill directory name')
            loaded_skills[sid] = _read_skill(package, sid, root)
    ordered_closure: list[str] = []
    seen: set[str] = set()

    def visit(skill_id: str) -> None:
        if skill_id in seen or skill_id not in loaded_skills:
            return
        seen.add(skill_id)
        ordered_closure.append(skill_id)
        for req in loaded_skills[skill_id].requires:
            visit(req)

    for skill_id in skills_list:
        visit(skill_id)
    if not all(skill_id in loaded_skills for skill_id in skills_list):
        return None

    existing_arch = spec.get('architecture')
    if architecture_flow_key(existing_arch) is not None:
        upgraded_arch = existing_arch
        strategy = 'bump-api-version'
    else:
        try:
            upgraded_arch, strategy = scaffold_v04_architecture(
                ordered_closure, legacy_architecture=existing_arch
            )
        except ValueError as error:
            raise HarnessError('MODE_INVALID', f'无法迁移旧版 v0.3 Mode 包：{error}') from error

    upgraded_spec = {'skills': list(skills_list)}
    if 'capabilities' in spec and spec['capabilities'] is not None:
        upgraded_spec['capabilities'] = spec['capabilities']
    upgraded_spec['architecture'] = upgraded_arch
    upgraded_doc = {
        'apiVersion': MODE_API_VERSION,
        'kind': 'ModeProjection',
        'metadata': {'id': mode_id},
        'spec': upgraded_spec,
    }
    mode_yaml.write_text(
        yaml.safe_dump(upgraded_doc, allow_unicode=True, sort_keys=False),
        encoding='utf-8',
        newline='\n',
    )
    return {
        'upgraded': True,
        'fromVersion': 'asl-wep/v0.3.0',
        'toVersion': MODE_API_VERSION,
        'strategy': strategy,
        'architecture': upgraded_arch,
        'message': (
            '检测到旧版 asl-wep/v0.3.0 Mode 包（不含 v0.4 architecture），已在临时预览/导入副本中自动生成兼容的 v0.4 架构脚手架；'
            '原始导入包保持只读未改动，导入后可继续整理具名 Workflow。'
        ),
    }


@contextmanager
def _opened_pack(source: str | Path):
    files = _read_package(Path(source).resolve())
    try:
        manifest = json.loads(files["plugin.json"], object_pairs_hook=_unique_object)
        _validate_manifest(manifest)
        extension = manifest["extensions"][NAMESPACE]
        mode_id = extension["mode"]
        hashes = extension["files"]
        executable = extension.get("executableFiles", [])
        if manifest["$schema"] != SCHEMA or type(extension["formatVersion"]) is not int or extension["formatVersion"] != 1 or not isinstance(hashes, dict):
            _fail("unsupported ASL package version")
        payload = {name: data for name, data in files.items() if name != "plugin.json"}
        if hashes != {name: _digest(data) for name, data in payload.items()}:
            _fail("package digest mismatch or unlisted content")
        if not isinstance(executable, list) or any(not isinstance(name, str) or name not in payload for name in executable):
            _fail("invalid executable file metadata")
        _safe_path(mode_id)
        if "/" in mode_id:
            _fail("invalid Mode id")
    except (KeyError, TypeError, ValueError) as error:
        raise HarnessError("PACK_INVALID", "ASL snapshot manifest is missing or invalid; generic plugins need a separate adoption path") from error
    report = _review(payload)
    with tempfile.TemporaryDirectory(prefix="asl-pack-read-") as temporary:
        root = Path(temporary)
        restored = {}
        restored_names = {}
        for name, data in payload.items():
            if name.startswith("skills/"):
                relative = name
            elif name.startswith(f"{NAMESPACE}/modes/{mode_id}/") or name == f"{NAMESPACE}/PROFILE.md":
                relative = name.removeprefix(f"{NAMESPACE}/")
            elif name.startswith(f'{NAMESPACE}/notices/') and re.fullmatch(r'(?i)(license|copying|notice)(\.[\w-]+)?', name.split('/')[-1]) and len(name.split('/')) == 3:
                relative = f'modes/{mode_id}/notices/{name.split("/")[-1]}'
            else:
                _fail(f"unsupported ASL snapshot content: {name}")
            previous = restored_names.get(relative.casefold())
            if previous is not None and (previous != relative or restored[previous] != data):
                _fail(f'restored package path collision: {previous} / {relative}')
            restored_names[relative.casefold()] = relative
            restored[relative] = data
        restored.setdefault("PROFILE.md", b"# Profile\n\nConfigure personal preferences locally.\n")
        restored["WORKSPACE.md"] = b"# Work environment\n"
        _write_files(root, restored)
        for name in executable:
            if name.startswith("skills/"):
                (root / name).chmod(0o755)
            elif name.startswith(f'{NAMESPACE}/modes/{mode_id}/'):
                (root / name.removeprefix(f'{NAMESPACE}/')).chmod(0o755)
        for area in LIFECYCLE_AREAS:
            (root / area).mkdir()
        migration = _upgrade_legacy_v03_mode_in_temp(root, mode_id)
        workspace = Workspace.open(root)
        if set(workspace.skills) != set(workspace.mode_skill_ids(mode_id)):
            _fail("package contains Skills outside the selected Mode closure")
        yield workspace, {"operation": "mode.inspect", "mode": mode_id, "skills": sorted(workspace.skills),
                          "files": sorted(files), "contentDigest": _content_digest(files),
                          "includedProfile": f"{NAMESPACE}/PROFILE.md" in files,
                          **({"migration": migration} if migration is not None else {}),
                          **report}


def inspect_pack(source: str | Path) -> dict:
    with _opened_pack(source) as (_, report):
        return report


def _comparison_text(data: bytes | None) -> str | None:
    if data is None or b'\0' in data:
        return None
    try:
        return data.decode('utf-8-sig').replace('\r\n', '\n')
    except UnicodeDecodeError:
        return None


def _package_differences(local: Path, incoming: Path, *, mode: bool = False) -> list[dict]:
    def files(root):
        return {p.relative_to(root).as_posix(): p for p in _package_paths(root) if p.is_file()}
    before, after = files(local), files(incoming)
    result = []
    for name in sorted(before.keys() | after.keys()):
        a = before[name].read_bytes() if name in before else None
        b = after[name].read_bytes() if name in after else None
        if a == b:
            continue
        left, right = _comparison_text(a), _comparison_text(b)
        kind = 'added' if a is None else 'removed' if b is None else 'content'
        if left is not None and left == right:
            kind = 'line-endings'
        elif mode and name == 'SOURCE.md' and right is not None and '<!-- asl:upstream -->' in right:
            strip = lambda text: re.sub(r'<!-- asl:upstream -->.*?<!-- /asl:upstream -->', '', text, flags=re.S).strip()
            if strip(left or '# Source') == strip(right):
                kind = 'source-record'
        entry = {'path': name, 'kind': kind}
        if kind not in {'line-endings', 'source-record'}:
            if max(len(a or b''), len(b or b'')) <= 1024 * 1024 and (a is None or left is not None) and (b is None or right is not None):
                delta = ''.join(difflib.unified_diff((left or '').splitlines(True), (right or '').splitlines(True),
                                                   fromfile='本地/' + name, tofile='导入版本/' + name, n=3))
                entry.update(diff=delta[:12000], truncated=len(delta) > 12000)
            else:
                entry['binary'] = True
        result.append(entry)
    return result


def import_pack(source: str | Path, target: str | Path, *, check: bool = False, replace: bool = False, expected: str | None = None) -> dict:
    if check:
        return _import_pack(source, target, check=True, replace=replace, expected=expected)
    with environment_write_lock(target):
        return _import_pack(source, target, replace=replace, expected=expected)


def _import_pack(source: str | Path, target: str | Path, *, check: bool = False, replace: bool = False, expected: str | None = None) -> dict:
    destination = Path(target).resolve()
    with _opened_pack(source) as (incoming, report):
        mode_id = report["mode"]
        existing = Workspace.open(destination) if destination.exists() else None
        observed = _environment_fingerprints(existing) if existing else {}
        actions = {}
        differences = {}
        packages = {f"skills/{name}": item.path for name, item in incoming.skills.items()}
        packages[f"modes/{mode_id}"] = incoming.modes[mode_id].path
        for relative, package in packages.items():
            local = destination / relative
            safe_write_path(destination, local)
            if not local.resolve().is_relative_to(destination):
                _fail(f"import target escapes Environment: {relative}")
            changes = _package_differences(local, package, mode=relative.startswith('modes/')) if local.exists() else []
            differences[relative] = changes
            significant = [c for c in changes if c['kind'] != 'line-endings']
            actions[relative] = ('add' if not local.exists() else 'unchanged' if not significant
                                 else 'source-update' if all(c['kind'] == 'source-record' for c in significant)
                                 else 'replace' if replace else 'conflict')
            if actions[relative] == 'source-update':
                safe_write_path(destination, local / 'SOURCE.md')
        conflicts = [path for path, action in actions.items() if action == "conflict"]
        changes = [path for path, action in actions.items() if action in {"add", "replace", "source-update"}]
        changed_skills = {path.split("/")[1] for path, action in actions.items() if path.startswith("skills/") and action != "unchanged"}
        affected = sorted(name for name in existing.modes if changed_skills.intersection(existing.mode_skill_ids(name))) if existing else []
        local_fingerprints = {name: package_fingerprint(destination / name) if (destination / name).exists() else None for name in packages}
        mode_fingerprints = {name: package_fingerprint(mode.path) for name, mode in existing.modes.items()} if existing else {}
        fingerprint = _digest(json.dumps({
            "content": report["contentDigest"], "target": str(destination),
            "local": local_fingerprints, "modes": mode_fingerprints,
        }, sort_keys=True).encode())
        if expected is not None and expected != fingerprint:
            raise HarnessError("PACK_PREVIEW_STALE", "本地内容或导入包已改变，请重新查看导入预览")
        result = {**report, "operation": "mode.import", "target": str(destination), "check": check,
                  "fingerprint": fingerprint,
                  "actions": actions, "differences": differences, "conflicts": conflicts, "affectedModes": affected,
                  "changed": bool(changes), "profileAction": "preserved" if existing else "imported" if report["includedProfile"] else "local-default"}
        incoming_fingerprints = {name: package_fingerprint(packages[name]) for name in changes}
        incoming_environment_fingerprint = package_fingerprint(incoming.root)
        source_records = {name: (packages[name] / 'SOURCE.md').read_bytes()
                          for name in changes if actions[name] == 'source-update'}
        source_path = Path(source).resolve()
        members = {package: f'{NAMESPACE + "/" if relative.startswith("modes/") else ""}{relative}'
                   for relative, package in packages.items()}
        file_roots = {package: str(source_path / member) if source_path.is_dir() else f'{source_path}!/{member}'
                      for package, member in members.items()}
        from .mermaid import validate_packages, validate_documents
        result['diagrams'] = validate_packages([packages[name] for name in changes if actions[name] != 'source-update'],
                                              file_roots=file_roots)
        source_diagrams = validate_documents([{'file': file_roots[packages[name]] + '/SOURCE.md',
                                               'text': data.decode('utf-8')}
                                              for name, data in source_records.items()])
        result['diagrams']['rendered'] += source_diagrams['rendered']
        result['diagrams']['validated'] = result['diagrams'].get('validated', 0) + source_diagrams.get('validated', 0)
        if existing and not conflicts:
            replace_record(existing, skills={**existing.skills, **incoming.skills},
                           modes={**existing.modes, **incoming.modes})._validate_graph()
        if check:
            return result
        if conflicts:
            raise HarnessError("PACK_CONFLICT", "local content conflict: " + ", ".join(conflicts) + "; review and use --replace explicitly")
        unchanged = {**local_fingerprints, **{f'modes/{name}': digest for name, digest in mode_fingerprints.items()}}
        if any((package_fingerprint(destination / name) if (destination / name).exists() else None) != digest
               for name, digest in unchanged.items()):
            raise HarnessError('PACK_PREVIEW_STALE', '渲染期间本地内容已改变，请重新查看导入预览；未覆盖新内容')
        _require_unchanged(observed, 'PACK_PREVIEW_STALE')
        if existing is None:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".asl-import-", dir=destination.parent) as temporary:
                staged = Path(temporary) / "incoming"
                shutil.copytree(incoming.root, staged)
                if package_fingerprint(staged) != incoming_environment_fingerprint:
                    raise HarnessError('ADOPTION_STALE', '采用字节与已验收快照不一致，请重新验收；未创建工作环境')
                Workspace.open(staged).sync_workspace_view()
                Workspace.open(staged)
                staged.rename(destination)
        elif changes:
            with _rollback_paths(destination, [*changes, "WORKSPACE.md"]):
                for relative in changes:
                    if actions[relative] == 'source-update':
                        (destination / relative / 'SOURCE.md').write_bytes(source_records[relative])
                    else:
                        _replace_package(packages[relative], destination / relative, expected=incoming_fingerprints[relative])
                Workspace.open(destination).sync_workspace_view()
                Workspace.open(destination)
        result["gitStatus"] = _git_status(destination, [*changes, "WORKSPACE.md"])
        return result
