from pathlib import Path
import json
import os
import subprocess
import sys

import pytest

from asl_harness import management
from asl_harness.workspace import HarnessError, Workspace
from test_mode_only import _environment, _mode


def test_source_files_reads_unadopted_package_without_writing(tmp_path):
    source = tmp_path / 'source'
    (source / 'references').mkdir(parents=True)
    (source / 'SKILL.md').write_text('# Read\n[Guide](references/guide.md)\n', encoding='utf-8')
    (source / 'references/guide.md').write_text('Guide\n', encoding='utf-8')
    (source / 'image.bin').write_bytes(b'\0\xff')
    (source / 'large.txt').write_bytes(b'x' * (1024 * 1024 + 1))
    (source / '.env').write_text('PRIVATE=value', encoding='utf-8')
    (source / 'node_modules').mkdir()
    (source / 'node_modules/ignore.txt').write_text('ignored', encoding='utf-8')
    before = {p.relative_to(source): p.read_bytes() for p in source.rglob('*') if p.is_file()}
    data = management.source_files(source, 'references/guide.md')
    assert data['document'] == before[Path('references/guide.md')].decode('utf-8')
    assert {f['path'] for f in data['files']} == {'SKILL.md', 'references/guide.md', 'image.bin', 'large.txt'}
    assert all(not f['editable'] for f in data['files'])
    assert management.source_files(source, 'image.bin')['document'] is None
    assert management.source_files(source, 'large.txt')['document'] is None
    for file in ['../outside.md', str(source / 'SKILL.md'), '.env', 'node_modules/ignore.txt']:
        with pytest.raises(HarnessError):
            management.source_files(source, file)
    assert before == {p.relative_to(source): p.read_bytes() for p in source.rglob('*') if p.is_file()}


def test_source_files_excludes_links_before_reading(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'SKILL.md').write_text('# Read\n', encoding='utf-8')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'private.md').write_text('private', encoding='utf-8')
    try:
        (source / 'linked').symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != 'nt':
            raise
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(source / 'linked'), str(outside)], check=True, capture_output=True)
    assert [f['path'] for f in management.source_files(source)['files']] == ['SKILL.md']
    for file in ['linked/private.md']:
        with pytest.raises(HarnessError):
            management.source_files(source, file)


def test_first_mode_adopts_complete_skill_without_agent_or_placeholder(tmp_path):
    source = tmp_path / 'ordinary-skill'
    source.mkdir()
    original = b'---\nname: reading\ndescription: Read material\n---\n# Reading\n'
    (source / 'SKILL.md').write_bytes(original)
    (source / 'scripts').mkdir()
    (source / 'scripts/read.py').write_bytes(b'print("read")\n')
    request = {'id': 'first', 'document': '# 我的工作\n', 'skills': ['reading'],
               'architecture': {'shared': ['reading'], 'paradigms': []},
               'sources': [{'id': 'reading', 'source': str(source)}]}
    target = tmp_path / 'new-library'
    preview = management.create_mode(target, request, check=True)
    assert not target.exists()
    assert preview['skills'] == ['reading']
    result = management.create_mode(target, request, expected=preview['fingerprint'])
    assert result['mode'] == 'first'
    workspace = Workspace.open(target)
    assert list(workspace.modes) == ['first']
    assert list(workspace.skills) == ['reading']
    assert (target / 'skills/reading/SKILL.md').read_bytes() == original
    assert (target / 'skills/reading/scripts/read.py').read_bytes() == b'print("read")\n'
    assert (source / 'SKILL.md').read_bytes() == original
    assert not (source / 'SOURCE.md').exists()
    from asl_harness.portable import export_pack, inspect_pack
    bundle = tmp_path / 'first-mode.zip'
    export_pack(target, 'first', bundle)
    assert inspect_pack(bundle)['skills'] == ['reading']
    with pytest.raises(HarnessError):
        management.create_mode(target, request)


def test_first_mode_rejects_stale_sources_and_missing_dependencies_before_write(tmp_path):
    source = tmp_path / 'ordinary'
    source.mkdir()
    (source / 'SKILL.md').write_text('---\nname: reading\ndescription: Read\n---\n# Reading\n', encoding='utf-8')
    request = {'id': 'first', 'document': '# Work\n', 'skills': ['reading'],
               'architecture': {'shared': ['reading'], 'paradigms': []},
               'sources': [{'id': 'reading', 'source': str(source)}]}
    target = tmp_path / 'new'
    preview = management.create_mode(target, request, check=True)
    (source / 'SKILL.md').write_text('---\nname: reading\ndescription: Changed\n---\n# Reading\n', encoding='utf-8')
    with pytest.raises(HarnessError) as error:
        management.create_mode(target, request, expected=preview['fingerprint'])
    assert error.value.code == 'PACK_PREVIEW_STALE'
    assert not target.exists()
    (source / 'SKILL.md').write_text('---\nname: reading\ndescription: Read\nmetadata:\n  asl:\n    requires: [missing]\n---\n# Reading\n', encoding='utf-8')
    with pytest.raises(HarnessError):
        management.create_mode(target, request, check=True)
    assert not target.exists()


@pytest.mark.parametrize('in_skill', [False, True])
def test_first_mode_render_feedback_points_to_caller_draft(tmp_path, in_skill, monkeypatch):
    from contextlib import contextmanager
    temporary_directory = management.tempfile.TemporaryDirectory

    @contextmanager
    def aliased_temporary(**kwargs):
        with temporary_directory(**kwargs) as temporary:
            path = Path(temporary)
            yield str(path / '..' / path.name) if kwargs.get('prefix') == 'asl-first-mode-' else temporary

    monkeypatch.setattr(management.tempfile, 'TemporaryDirectory', aliased_temporary)
    source = tmp_path / 'ordinary'
    source.mkdir()
    invalid = '```mermaid\nflowchart LR\n A -->[\n```\n'
    (source / 'SKILL.md').write_text('---\nname: reading\ndescription: Read\n---\n# Reading\n' + (invalid if in_skill else ''), encoding='utf-8')
    request = {'id': 'first', 'document': '# Work\n' + ('' if in_skill else invalid), 'skills': ['reading'],
               'architecture': {'shared': ['reading'], 'paradigms': []},
               'sources': [{'id': 'reading', 'source': str(source)}]}
    target = tmp_path / 'new'
    with pytest.raises(HarnessError) as error:
        management.create_mode(target, request, check=True)
    assert error.value.code == 'MERMAID_RENDER_FAILED'
    expected = str(source / 'SKILL.md').replace('\\', '/') if in_skill else 'request.document'
    assert error.value.details[0]['file'].replace('\\', '/') == expected
    assert 'asl-first-mode-' not in str(error.value)
    assert not target.exists()


def test_complete_skill_file_read_edit_and_stale_protection(tmp_path):
    root = _environment(tmp_path)
    script = root / 'skills/creator/scripts/main.py'
    script.parent.mkdir()
    script.write_bytes(b'print(1)\n')
    data = management.skill_files(root, 'creator', 'scripts/main.py')
    assert data['document'] == 'print(1)\n'
    assert any(f['path'] == 'scripts/main.py' for f in data['files'])
    request = {'operation': 'skill.file.save', 'id': 'creator', 'file': 'scripts/main.py',
               'document': 'print(2)\n', 'expected': data['fingerprint']}
    management.edit(root, request, check=True)
    assert script.read_text() == 'print(1)\n'
    management.edit(root, request)
    assert script.read_text() == 'print(2)\n'
    with pytest.raises(HarnessError, match='刷新'):
        management.edit(root, request)
    for path in ('../SOURCE.md', '/etc/passwd', '.env', 'scripts/../../PROFILE.md'):
        with pytest.raises(HarnessError):
            management.skill_files(root, 'creator', path)


def test_catalog_reuses_each_modes_membership_within_one_request(tmp_path, monkeypatch):
    root = _environment(tmp_path)
    workspace = Workspace.open(root)
    expected = management.catalog(workspace)
    calls = []
    original = Workspace.mode_skill_ids

    def counted(self, mode):
        calls.append(mode)
        return original(self, mode)

    monkeypatch.setattr(Workspace, 'mode_skill_ids', counted)
    assert management.catalog(workspace) == expected
    assert len(calls) <= len(workspace.modes), '目录应复用 summary 已解析的成员，不逐 Skill 重算'


def test_membership_deduplicates_without_quadratic_id_comparisons():
    from types import SimpleNamespace
    comparisons = []

    class Identifier(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            comparisons.append(1)
            return super().__eq__(other)

    ids = [Identifier(f'skill-{i}') for i in range(300)]
    workspace = SimpleNamespace(modes={'m': SimpleNamespace(skill_roots=ids)},
                                skills={sid: SimpleNamespace(requires=()) for sid in ids})
    assert Workspace.mode_skill_ids(workspace, 'm') == tuple(ids)
    assert len(comparisons) < 1000, '已访问检查不应遍历有序结果列表'


def test_invalid_skill_file_edit_never_overwrites_original(tmp_path):
    root = _environment(tmp_path)
    data = management.skill_files(root, 'creator')
    request = {'operation': 'skill.file.save', 'id': 'creator', 'file': 'SKILL.md',
               'document': 'Not valid skill metadata', 'expected': data['fingerprint']}
    with pytest.raises(HarnessError):
        management.edit(root, request)
    assert (root / 'skills/creator/SKILL.md').read_text(encoding='utf-8') == data['document']


def test_file_editor_preserves_windows_line_endings(tmp_path):
    root = _environment(tmp_path)
    path = root / 'skills/creator/example.txt'
    path.write_bytes(b'one\r\ntwo\r\n')
    data = management.skill_files(root, 'creator', 'example.txt')
    management.edit(root, {'operation': 'skill.file.save', 'id': 'creator', 'file': 'example.txt',
                          'document': 'one\ntwo\nthree\n', 'expected': data['fingerprint']})
    assert path.read_bytes() == b'one\r\ntwo\r\nthree\r\n'


def test_packaged_guide_names_its_own_core_not_an_old_global_cli(tmp_path, monkeypatch):
    root = _environment(tmp_path)
    monkeypatch.setattr(management.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(management.sys, 'executable', 'C:/ASL Workspace/resources/core/asl-harness.exe')
    guide = management.editing_guide(root, 'creator-studio')['document']
    assert '"C:/ASL Workspace/resources/core/asl-harness.exe" environment.catalog' in guide
    assert '不要误用电脑上旧版本' in guide


def test_map_schema_is_editable_portable_and_rejects_unsafe_fields(tmp_path):
    root = _environment(tmp_path)
    mode = management.catalog(root)['modes'][0]
    request = {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
               'document': mode['document'], 'skills': mode['roots'],
               'capabilities': [{'title': '探索', 'skills': ['creator'], 'icon': '🔎', 'color': '#007AFF'}]}
    management.edit(root, request)
    current = management.catalog(root)['modes'][0]
    assert current['capabilities'][0]['icon'] == '🔎'
    request['expected'] = current['fingerprint']
    with pytest.raises(HarnessError):
        management.edit(root, {**request, 'presentation': {'layout': 'tree'}})
    for icon in ('<svg onload="alert(1)"/>', '<svg><script>1</script></svg>', '<svg><image href="https://evil"/></svg>'):
        with pytest.raises(HarnessError):
            management.edit(root, {**request, 'capabilities': [{'title': '探索', 'skills': ['creator'], 'icon': icon}]})
    request['capabilities'][0]['icon'] = '<svg viewBox="0 0 24 24"><path d="M2 2 L20 20" stroke="currentColor"/></svg>'
    management.edit(root, request)


def test_mode_architecture_is_local_editable_and_portable_without_process_fields(tmp_path):
    from asl_harness.portable import export_pack, import_pack
    root = _environment(tmp_path)
    mode = management.catalog(root)['modes'][0]
    original_arch = mode['architecture']
    architecture = {
        'nodes': [
            {'skill': 'foundation', 'title': '内容积累', 'icon': '🧠', 'color': '#007AFF'},
            {'skill': 'creator', 'note': '本地沉淀的表达经验'},
        ],
        'shared': [],
        'workflows': [
            {
                'id': 'core-write',
                'title': '核心创作流',
                'description': '内容积累与表达协作',
                'skills': ['foundation', 'creator'],
                'edges': [
                    {'from': 'foundation', 'to': 'creator', 'label': '参考'},
                    {'from': 'creator', 'to': 'foundation', 'label': '回流'},
                ],
            }
        ],
    }
    request = {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
               'document': mode['document'], 'skills': mode['roots'], 'architecture': architecture}
    management.edit(root, request, check=True)
    assert management.catalog(root)['modes'][0]['architecture'] == original_arch
    management.edit(root, request)
    assert management.catalog(root)['modes'][0]['architecture'] == architecture
    assert Workspace.open(root).modes[mode['id']].architecture == architecture
    pack = tmp_path / 'architecture.zip'
    export_pack(root, mode['id'], pack)
    target = tmp_path / 'imported'
    import_pack(pack, target)
    assert management.catalog(target)['modes'][0]['architecture'] == architecture
    guide = management.editing_guide(root, mode['id'])['document']
    assert 'spec.architecture' in guide and '不要求操作步骤' in guide
    mode = management.catalog(root)['modes'][0]
    with pytest.raises(HarnessError, match='architecture'):
        management.edit(root, {**request, 'expected': mode['fingerprint'], 'architecture': None})
    assert (root / 'skills/creator/SKILL.md').exists()


def test_architecture_rejects_only_structural_errors_and_prunes_removed_references(tmp_path):
    root = _environment(tmp_path)
    mode = management.catalog(root)['modes'][0]
    request = {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
               'document': mode['document'], 'skills': mode['roots']}
    base = {'shared': ['foundation', 'creator'], 'workflows': []}
    invalid = [
        {**base, 'nodes': [{'skill': 'outside'}]},
        {**base, 'nodes': [{'skill': 'creator', 'parent': 'foundation'}]},
        {**base, 'nodes': [{'title': '非技能节点'}]},
        {**base, 'nodes': [{'skill': 'creator'}, {'skill': 'creator'}]},
        {'shared': [], 'workflows': [{'id': 'w', 'title': 'W', 'description': 'D', 'skills': ['creator'],
                                      'edges': [{'from': 'creator', 'to': 'missing', 'label': 'x'}]}]},
        {**base, 'nodes': [{'skill': 'creator', 'script': 'run()'}]},
        {**base, 'nodes': [{'skill': 'creator', 'icon': '<svg onload="bad()"/>'}]},
    ]
    for value in invalid:
        with pytest.raises(HarnessError, match='架构|SVG'):
            management.edit(root, {**request, 'architecture': value})
    architecture = {
        'nodes': [{'skill': 'creator'}, {'skill': 'foundation'}],
        'shared': [],
        'workflows': [{
            'id': 'core', 'title': '主链', 'description': '创作主链',
            'skills': ['creator', 'foundation'],
            'edges': [{'from': 'creator', 'to': 'foundation', 'label': '素材'}],
        }],
    }
    management.edit(root, {**request, 'architecture': architecture})
    mode = management.catalog(root)['modes'][0]
    management.edit(root, {**request, 'expected': mode['fingerprint'], 'skills': ['foundation']})
    assert management.catalog(root)['modes'][0]['architecture'] == {
        'nodes': [{'skill': 'foundation'}],
        'shared': [],
        'workflows': [{'id': 'core', 'title': '主链', 'description': '创作主链',
                       'skills': ['foundation'], 'edges': []}],
    }
    assert (root / 'skills/creator/SKILL.md').exists()


def test_architecture_edges_reference_mode_skills_without_redeclaring_nodes(tmp_path):
    root = _environment(tmp_path)
    mode = management.catalog(root)['modes'][0]
    arch = {
        'shared': [],
        'workflows': [{
            'id': 'core', 'title': '主链', 'description': '基础关系',
            'skills': ['foundation', 'creator'],
            'edges': [{'from': 'foundation', 'to': 'creator', 'label': '参考'}],
        }],
    }
    management.edit(root, {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
        'document': mode['document'], 'skills': mode['roots'], 'architecture': arch})
    assert management.catalog(root)['modes'][0]['architecture'] == {'nodes': [], **arch}


def test_cli_saves_utf8_input_even_when_host_stdio_is_ascii(tmp_path):
    root = _environment(tmp_path)
    document = "# 中文模式验收\n\n包含配图、研究与表达 🎨。\n"
    result = subprocess.run(
        [sys.executable, "-m", "asl_harness.commands", "environment.edit", "--workspace", str(root)],
        input=json.dumps({"operation": "mode.save", "id": "unicode-mode", "document": document,
                          "skills": ["foundation"], "architecture": {"shared": ["foundation"], "paradigms": []}}, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
             "PYTHONIOENCODING": "ascii:surrogateescape", "PYTHONUTF8": "0"},
    )
    assert result.returncode == 0, result.stdout.decode("utf-8")
    assert (root / "modes/unicode-mode/MODE.md").read_text(encoding="utf-8") == document


def test_catalog_uses_real_modes_and_reports_membership(tmp_path):
    root = _environment(tmp_path)
    report = management.catalog(root)
    assert report["modes"][0]["roots"] == ["creator"]
    assert report["skills"][0]["usedBy"] == ["creator-studio"]
    assert report["skills"][0]["fingerprint"]
    assert report["modes"][0]["title"] == "creator-studio"


def test_mode_edit_previews_then_updates_without_changing_skills(tmp_path):
    root = _environment(tmp_path)
    previous = (root / "skills/creator/SKILL.md").read_bytes()
    request = {
        "operation": "mode.save",
        "id": "analysis",
        "document": "# 分析\n\n研究产品。\n",
        "skills": ["foundation"],
        "architecture": {"shared": ["foundation"], "paradigms": []},
    }
    preview = management.edit(root, request, check=True)
    assert not (root / "modes/analysis").exists()
    assert preview["changedPaths"] == ["modes/analysis", "WORKSPACE.md"]
    result = management.edit(root, request)
    assert result["changed"]
    assert result['catalog'] == management.catalog(root)
    assert 'catalog' not in preview
    assert Workspace.open(root).modes["analysis"].skill_roots == ("foundation",)
    assert (root / "skills/creator/SKILL.md").read_bytes() == previous


def test_mode_update_requires_fresh_fingerprint(tmp_path):
    root = _environment(tmp_path)
    mode = management.catalog(root)["modes"][0]
    request = {
        "operation": "mode.save",
        "id": mode["id"],
        "document": "# 新名字\n\n说明。",
        "skills": ["foundation"],
        "expected": mode["fingerprint"],
    }
    (root / "modes/creator-studio/MODE.md").write_text(
        "# 别的任务修改\n", encoding="utf-8"
    )
    with pytest.raises(HarnessError, match="已被修改"):
        management.edit(root, request)


def test_skill_edit_preserves_assets_and_reports_all_modes(tmp_path):
    root = _environment(tmp_path)
    _mode(root, "other", ("foundation",))
    asset = root / "skills/foundation/example.txt"
    asset.write_text("keep", encoding="utf-8")
    skill = next(
        s for s in management.catalog(root)["skills"] if s["id"] == "foundation"
    )
    text = (
        (root / "skills/foundation/SKILL.md")
        .read_text(encoding="utf-8")
        .replace("完整执行", "认真执行")
    )
    request = {
        "operation": "skill.save",
        "id": "foundation",
        "document": text,
        "expected": skill["fingerprint"],
    }
    preview = management.edit(root, request, check=True)
    assert preview["affectedModes"] == ["creator-studio", "other"]
    management.edit(root, request)
    assert asset.read_text() == "keep"


def test_invalid_skill_edit_rolls_back(tmp_path):
    root = _environment(tmp_path)
    skill = next(s for s in management.catalog(root)["skills"] if s["id"] == "creator")
    original = (root / "skills/creator/SKILL.md").read_bytes()
    with pytest.raises(HarnessError):
        management.edit(
            root,
            {
                "operation": "skill.save",
                "id": "creator",
                "document": "invalid",
                "expected": skill["fingerprint"],
            },
        )
    assert (root / "skills/creator/SKILL.md").read_bytes() == original


def test_archive_is_explicit_and_preserves_full_mode(tmp_path):
    root = _environment(tmp_path)
    _mode(root, "other", ("foundation",))
    mode = next(m for m in management.catalog(root)["modes"] if m["id"] == "other")
    note = root / "modes/other/notes.md"
    note.write_text("personal note", encoding="utf-8")
    # Refresh the fingerprint after adding the note.
    mode = next(m for m in management.catalog(root)["modes"] if m["id"] == "other")
    request = {
        "operation": "mode.archive",
        "id": "other",
        "expected": mode["fingerprint"],
    }
    preview = management.edit(root, request, check=True)
    assert note.exists()
    result = management.edit(root, request)
    assert not (root / "modes/other").exists()
    assert (Path(result["archivePath"]) / "notes.md").read_text() == "personal note"


def test_referenced_skill_cannot_disappear(tmp_path):
    root = _environment(tmp_path)
    skill = next(
        s for s in management.catalog(root)["skills"] if s["id"] == "foundation"
    )
    with pytest.raises(HarnessError, match="仍被"):
        management.edit(
            root,
            {
                "operation": "skill.archive",
                "id": "foundation",
                "expected": skill["fingerprint"],
            },
        )


def test_local_skill_import_preserves_source_and_assets(tmp_path):
    root = _environment(tmp_path)
    source = _environment(tmp_path / "source") / "skills/foundation"
    (source / "manual.txt").write_text("complete package", encoding="utf-8")
    request = {
        "operation": "skill.import",
        "id": "foundation",
        "source": str(source),
        "mode": "creator-studio",
        "expected": next(
            s for s in management.catalog(root)["skills"] if s["id"] == "foundation"
        )["fingerprint"],
    }
    preview = management.edit(root, request, check=True)
    assert preview["affectedModes"] == ["creator-studio"]
    assert any(item['path'] == 'manual.txt' and item['change'] == 'added' and '+complete package' in item['diff']
               for item in preview['comparison']['files'])
    assert not (root / 'skills/foundation/manual.txt').exists()
    management.edit(root, request)
    assert (root / "skills/foundation/manual.txt").read_text() == "complete package"


def test_standard_skill_import_does_not_rewrite_upstream_instructions(tmp_path):
    root = _environment(tmp_path)
    source = tmp_path / "ordinary"
    source.mkdir()
    text = "---\nname: ordinary\ndescription: >-\n  A standard skill.\n---\n# 普通技能\n\nRead references first.\n"
    (source / "SKILL.md").write_text(text, encoding="utf-8")
    (source / "script.js").write_text("console.log('原脚本')", encoding="utf-8")
    request = {"operation": "skill.import", "id": "ordinary", "source": str(source), "mode": "creator-studio", "placement": "shared"}
    management.edit(root, request, check=True)
    assert not (root / "skills/ordinary").exists()
    management.edit(root, request)
    assert (root / "skills/ordinary/SKILL.md").read_text(encoding="utf-8") == text
    assert (root / "skills/ordinary/script.js").read_bytes() == (source / "script.js").read_bytes()
    assert not (source / "SOURCE.md").exists()
    assert source.as_uri() in (root / "skills/ordinary/SOURCE.md").read_text(encoding="utf-8")


def test_general_guide_supports_empty_environment_without_creating_files(tmp_path):
    root = tmp_path / 'new-environment'
    result = management.editing_guide(root)
    assert not root.exists()
    assert str(root.resolve()) in result['document']
    for text in ['工作目的', '不是一个人', 'ModeProjection', 'SOURCE.md', 'PROFILE.md', 'workspace.validate']:
        assert text in result['document']


def test_general_guide_describes_all_existing_modes_and_reports_invalid_content(tmp_path):
    root = _environment(tmp_path)
    (root / 'modes/creator-studio/MODE.md').write_text('# 长说明\n\n' + '重复原文' * 2000, encoding='utf-8')
    result = management.editing_guide(root)
    assert 'creator' in result['document']
    assert '一个完整 Skill 一个节点' in result['document']
    assert str(root / 'modes/creator-studio/MODE.md') in result['document']
    assert '重复原文' not in result['document']
    (root / 'modes/creator-studio/mode.yaml').write_text('broken: true', encoding='utf-8')
    result = management.editing_guide(root)
    assert '需要修正' in result['document']


def test_guide_can_repair_a_selected_broken_mode_without_mutating_it(tmp_path):
    root = _environment(tmp_path)
    file = root / 'modes/creator-studio/mode.yaml'
    file.write_text('broken: true', encoding='utf-8')
    guide = management.editing_guide(root, 'creator-studio')['document']
    assert '需要修正' in guide
    assert str(file) in guide
    assert 'workspace.validate' in guide
    assert file.read_text(encoding='utf-8') == 'broken: true'


def test_mode_categories_persist_and_do_not_change_membership(tmp_path):
    root = _environment(tmp_path)
    mode = management.catalog(root)["modes"][0]
    groups = [{"title": "我的研究", "skills": ["foundation"]}, {"title": "待培养", "skills": []}]
    request = {"operation": "mode.save", "id": mode["id"], "expected": mode["fingerprint"],
               "document": mode["document"], "skills": mode["roots"], "capabilities": groups}
    management.edit(root, request)
    mode = management.catalog(root)["modes"][0]
    assert mode["capabilities"] == groups
    assert mode["roots"] == ["creator"]
    # A normal Mode edit must not discard the user's map.
    request.pop("capabilities")
    request["expected"] = mode["fingerprint"]
    management.edit(root, request)
    assert management.catalog(root)["modes"][0]["capabilities"] == groups
    request["expected"] = management.catalog(root)["modes"][0]["fingerprint"]
    request["capabilities"] = [{"title": "重复", "skills": ["creator"]}, {"title": "重复", "skills": []}]
    with pytest.raises(HarnessError):
        management.edit(root, request)


def test_categories_travel_with_exported_mode_and_skill_import(tmp_path):
    from asl_harness.portable import export_pack, import_pack

    root = _environment(tmp_path)
    mode = management.catalog(root)["modes"][0]
    groups = [{"title": "我的分类", "skills": ["creator"]}, {"title": "待整理", "skills": []}]
    management.edit(root, {"operation": "mode.save", "id": mode["id"], "expected": mode["fingerprint"],
                           "document": mode["document"], "skills": mode["roots"], "capabilities": groups})
    source = tmp_path / "external"
    source.mkdir()
    (source / "SKILL.md").write_text("---\nname: external\ndescription: External skill\n---\n# External\n", encoding="utf-8")
    (source / "SOURCE.md").write_text("# Original source\n\n- Author: preserved\n", encoding="utf-8")
    origin = "https://github.com/example/skills/tree/" + "a" * 40 + "/external"
    management.edit(root, {"operation": "skill.import", "id": "external", "source": str(source),
                           "sourceOrigin": origin, "mode": mode["id"], "category": "待整理", "placement": "shared"})
    groups[1]["skills"] = ["external"]
    assert management.catalog(root)["modes"][0]["capabilities"] == groups
    assert "Author: preserved" in (root / "skills/external/SOURCE.md").read_text(encoding="utf-8")
    assert origin in (root / "skills/external/SOURCE.md").read_text(encoding="utf-8")
    package = tmp_path / "mode.zip"
    export_pack(root, mode["id"], package)
    target = tmp_path / "received"
    import_pack(package, target)
    assert management.catalog(target)["modes"][0]["capabilities"] == groups


def test_unknown_operation_and_path_escape_are_rejected(tmp_path):
    root = _environment(tmp_path)
    for request in [
        {"operation": "exec", "id": "x"},
        {"operation": "mode.save", "id": "../x"},
    ]:
        with pytest.raises(HarnessError):
            management.edit(root, request)


def test_changed_import_source_requires_another_preview(tmp_path):
    root = _environment(tmp_path)
    source = _environment(tmp_path / "source") / "skills/foundation"
    request = {
        "operation": "skill.import",
        "id": "foundation",
        "source": str(source),
        "expected": next(
            s for s in management.catalog(root)["skills"] if s["id"] == "foundation"
        )["fingerprint"],
    }
    preview = management.edit(root, request, check=True)
    (source / "extra.md").write_text("changed after preview", encoding="utf-8")
    with pytest.raises(HarnessError, match="导入来源已变化"):
        management.edit(
            root, {**request, "expectedSource": preview["sourceFingerprint"]}
        )
    assert not (root / "skills/foundation/extra.md").exists()


def test_linked_authored_file_is_not_edited_in_place(tmp_path):
    root = _environment(tmp_path)
    document = root / "skills/foundation/SKILL.md"
    origin = root / "skills/foundation/original.md"
    origin.write_bytes(document.read_bytes())
    document.unlink()
    try:
        document.symlink_to(origin)
    except OSError:
        pytest.skip("symlinks unavailable")
    report = management.catalog(root)
    assert not any(s['id'] == 'foundation' for s in report['skills'])
    assert any(issue['code'] == 'PATH_ESCAPE' for issue in report['issues'])
    with pytest.raises(HarnessError, match="链接"):
        management.edit(
            root,
            {
                "operation": "skill.save",
                "id": "foundation",
                "document": origin.read_text(encoding="utf-8"),
                "expected": management.package_fingerprint(document.parent),
            },
        )
    assert document.is_symlink()
    assert origin.read_bytes() == document.read_bytes()
