from pathlib import Path

import pytest
import yaml

from asl_harness import management
from asl_harness.workspace import Workspace, HarnessError
from asl_harness.portable import export_pack, import_pack
from test_mode_only import _environment


def architecture():
    return {'nodes': [], 'shared': ['foundation'], 'paradigms': [
        {'id': 'compose', 'title': '材料成稿', 'description': '根据已有资料组织文章，缺少资料时调用通用检索。',
         'skills': ['creator'], 'edges': []}]}


def test_new_protocol_requires_coverage_and_preserves_paradigms_on_roundtrip(tmp_path: Path):
    root = _environment(tmp_path)
    mode = management.catalog(root)['modes'][0]
    request = {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
               'skills': mode['roots'], 'document': mode['document'], 'architecture': architecture()}
    management.edit(root, request)
    path = root / 'modes/creator-studio/mode.yaml'
    data = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert data['apiVersion'] == 'asl-wep/v0.4.0'
    export_pack(root, mode['id'], tmp_path / 'shared.zip')
    import_pack(tmp_path / 'shared.zip', tmp_path / 'received')
    assert Workspace.open(tmp_path / 'received').modes[mode['id']].architecture == architecture()
    del data['spec']['architecture']
    path.write_text(yaml.safe_dump(data), encoding='utf-8')
    with pytest.raises(HarnessError, match='architecture'):
        Workspace.open(root)


def test_missing_members_and_unexplained_relations_are_rejected(tmp_path: Path):
    from asl_harness.map_schema import architecture_value
    value = architecture()
    value['shared'] = []
    with pytest.raises(ValueError, match='foundation'):
        architecture_value(value, {'foundation', 'creator'})
    value['paradigms'][0]['skills'].append('foundation')
    value['paradigms'][0]['edges'] = [{'from': 'foundation', 'to': 'creator'}]
    with pytest.raises(ValueError, match='label'):
        architecture_value(value, {'foundation', 'creator'})
    value['paradigms'][0]['edges'] = [{'from': 'foundation', 'to': 'creator', 'label': '素材'},
                                      {'from': 'creator', 'to': 'foundation', 'label': '补充依据'}]
    assert architecture_value(value, {'foundation', 'creator'}) == value


def test_removal_cleans_all_references_without_deleting_skill(tmp_path: Path):
    root = _environment(tmp_path)
    mode = management.catalog(root)['modes'][0]
    request = {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
               'skills': mode['roots'], 'document': mode['document'], 'architecture': architecture()}
    management.edit(root, request)
    mode = management.catalog(root)['modes'][0]
    management.edit(root, {k: v for k, v in {**request, 'expected': mode['fingerprint'],
                    'skills': ['foundation']}.items() if k != 'architecture'})
    assert management.catalog(root)['modes'][0]['architecture'] == {'nodes': [], 'shared': ['foundation'], 'paradigms': []}
    assert (root / 'skills/creator/SKILL.md').exists()


def test_new_members_need_explicit_placement(tmp_path: Path):
    from test_mode_only import _skill
    root = _environment(tmp_path)
    _skill(root, 'new-skill')
    mode = management.catalog(root)['modes'][0]
    request = {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
               'skills': mode['roots'], 'document': mode['document'], 'architecture': architecture()}
    management.edit(root, request)
    mode = management.catalog(root)['modes'][0]
    change = {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
              'document': mode['document'], 'skills': [*mode['roots'], 'new-skill']}
    with pytest.raises(HarnessError, match='新加入'):
        management.edit(root, change)
    management.edit(root, {**change, 'placement': 'compose'})
    assert management.catalog(root)['modes'][0]['architecture']['paradigms'][0]['skills'] == ['creator', 'new-skill']


def test_paradigm_contract_and_root_notices_reach_projection_and_roundtrip(tmp_path):
    from asl_harness.adapters import _mode_instructions
    root = _environment(tmp_path)
    (root / 'LICENSE').write_text('Test license attribution', encoding='utf-8')
    mode = management.catalog(root)['modes'][0]
    management.edit(root, {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
                          'document': mode['document'], 'skills': mode['roots'], 'architecture': architecture()})
    workspace = Workspace.open(root)
    text = _mode_instructions(workspace, mode['id'])
    assert '材料成稿' in text and '通用能力' in text
    export_pack(root, mode['id'], tmp_path / 'one.zip')
    received = tmp_path / 'received'
    import_pack(tmp_path / 'one.zip', received)
    assert (received / 'modes' / mode['id'] / 'notices/LICENSE').read_text() == 'Test license attribution'
    assert not (received / 'skills/creator/LICENSE').exists()
    export_pack(received, mode['id'], tmp_path / 'two.zip')
    second = tmp_path / 'second'
    import_pack(tmp_path / 'two.zip', second)
    assert (second / 'modes' / mode['id'] / 'notices/LICENSE').exists()


def test_new_mode_cannot_omit_architecture_or_downgrade_it(tmp_path):
    root = _environment(tmp_path)
    request = {'operation': 'mode.save', 'id': 'new-mode', 'document': '# New',
               'skills': ['foundation']}
    with pytest.raises(HarnessError, match='architecture'):
        management.edit(root, request)
    assert not (root / 'modes/new-mode').exists()
    management.edit(root, {**request, 'architecture': {'shared': ['foundation'], 'paradigms': []}})
    mode = next(m for m in management.catalog(root)['modes'] if m['id'] == 'new-mode')
    with pytest.raises(HarnessError, match='architecture'):
        management.edit(root, {**request, 'expected': mode['fingerprint'], 'architecture': None})


def test_import_requires_placement_before_any_file_changes(tmp_path):
    from test_mode_only import _skill
    root = _environment(tmp_path / 'environment')
    mode = management.catalog(root)['modes'][0]
    management.edit(root, {'operation': 'mode.save', 'id': mode['id'], 'expected': mode['fingerprint'],
                          'document': mode['document'], 'skills': mode['roots'], 'architecture': architecture()})
    _skill(tmp_path / 'upstream', 'new-skill')
    source = tmp_path / 'upstream/skills/new-skill'
    request = {'operation': 'skill.import', 'source': str(source), 'id': 'new-skill', 'mode': mode['id']}
    path = root / 'modes' / mode['id'] / 'mode.yaml'
    before = path.read_bytes()
    with pytest.raises(HarnessError, match='新加入'):
        management.edit(root, request)
    assert path.read_bytes() == before
    assert not (root / 'skills/new-skill').exists()
    management.edit(root, {**request, 'placement': 'shared'})
    assert Workspace.open(root).modes[mode['id']].architecture['shared'] == ['foundation', 'new-skill']
    assert (root / 'skills/new-skill/SKILL.md').read_bytes() == (source / 'SKILL.md').read_bytes()


@pytest.mark.parametrize('fence,source', [('```', 'flowchart LR\n skill_creator --> skill_foundation'),
                                          ('~~~~', 'sequenceDiagram\n participant skill_creator\n participant skill_foundation\n skill_creator->>skill_foundation: 当前关系')])
def test_authored_mermaid_is_the_only_relationship_sent_to_host(tmp_path, fence, source):
    from asl_harness.adapters import _mode_instructions
    root = _environment(tmp_path)
    package = root / 'modes/creator-studio'
    data = yaml.safe_load((package / 'mode.yaml').read_text(encoding='utf-8'))
    data['apiVersion'] = 'asl-wep/v0.4.0'
    data['spec']['architecture'] = {'shared': [], 'paradigms': [
        {'id': 'compose', 'title': '材料成稿', 'description': '成员归属保持可见',
         'skills': ['creator', 'foundation'],
         'edges': [{'from': 'foundation', 'to': 'creator', 'label': '过时关系不得重复输出'}]}]}
    (package / 'mode.yaml').write_text(yaml.safe_dump(data), encoding='utf-8')
    document = f'# 当前工作图\n\n{fence}mermaid\n{source}\n{fence}\n'
    (package / 'MODE.md').write_text(document, encoding='utf-8')
    text = _mode_instructions(Workspace.open(root), 'creator-studio')
    assert document.strip() in text
    assert '成员归属保持可见' in text
    assert 'creator, foundation' in text
    assert '过时关系不得重复输出' not in text
    assert (package / 'MODE.md').read_text(encoding='utf-8') == document


def test_multi_workflow_architecture_and_semantic_extensions_roundtrip(tmp_path: Path):
    from asl_harness.adapters import _mode_instructions
    from asl_harness.map_schema import architecture_value, prune_architecture, place_skills
    from test_mode_only import _skill

    root = _environment(tmp_path)
    _skill(root, 'polish')
    arch = {
        'nodes': [],
        'shared': ['foundation'],
        'workflows': [
            {
                'id': 'core-article',
                'title': '核心长文主链',
                'kind': 'core',
                'description': '从选题与资料核对到成稿交付的核心工作流。',
                'entry_criteria': '需要发布完整深度长文',
                'outputs': ['01-outline.md', 'final-article.md'],
                'checkpoints': ['核对事实来源', '完成语言润色'],
                'skills': ['creator'],
                'edges': [],
            },
            {
                'id': 'fast-polish',
                'title': '快编润色变体',
                'kind': 'variant',
                'evolves_from': 'core-article',
                'description': '已有初稿时跳过重型研究，直接精修润色。',
                'entry_criteria': ['已有用户初稿', '不需要全新调研'],
                'outputs': 'polished.md',
                'checkpoints': '保留原意并消除空话',
                'skills': ['creator', 'polish'],
                'edges': [{'from': 'creator', 'to': 'polish', 'label': '初稿交接'}],
            },
        ],
    }
    mode = management.catalog(root)['modes'][0]
    management.edit(root, {
        'operation': 'mode.save',
        'id': mode['id'],
        'expected': mode['fingerprint'],
        'skills': ['creator', 'polish'],
        'document': mode['document'],
        'architecture': arch,
    })

    workspace = Workspace.open(root)
    saved = workspace.modes[mode['id']].architecture
    assert saved == arch
    assert management.catalog(root)['modes'][0]['architectureStatus'] == 'defined'

    instructions = _mode_instructions(workspace, mode['id'])
    assert '### Workflows' in instructions
    assert '核心长文主链' in instructions
    assert '演化自：core-article' in instructions
    assert '适用入口：需要发布完整深度长文' in instructions
    assert '阶段产物：01-outline.md；final-article.md' in instructions
    assert '质量检查点：核对事实来源；完成语言润色' in instructions
    assert 'not a Workflow' not in instructions
    assert 'second execution scheduler' in instructions

    # Placement works with workflows key
    placed = place_skills(saved, ['extra'], 'fast-polish')
    assert placed['workflows'][1]['skills'] == ['creator', 'polish', 'extra']

    # Pruning drops dangling evolves_from if parent workflow disappears
    pruned = prune_architecture(saved, {'foundation', 'polish'})
    assert [w['id'] for w in pruned['workflows']] == ['fast-polish']
    assert 'evolves_from' not in pruned['workflows'][0]

    # Validation rejects dual keys, invalid kind, self/dangling evolves_from, unknown keys
    with pytest.raises(ValueError, match='不能同时存在'):
        architecture_value({**arch, 'paradigms': []}, {'foundation', 'creator', 'polish'})
    bad_kind = {**arch, 'workflows': [{**arch['workflows'][0], 'kind': 'linear'}]}
    with pytest.raises(ValueError, match='kind'):
        architecture_value(bad_kind, {'foundation', 'creator'})
    bad_parent = {**arch, 'workflows': [{**arch['workflows'][0], 'evolves_from': 'missing-flow'}]}
    with pytest.raises(ValueError, match='evolves_from'):
        architecture_value(bad_parent, {'foundation', 'creator'})
    bad_self = {**arch, 'workflows': [{**arch['workflows'][0], 'evolves_from': 'core-article'}]}
    with pytest.raises(ValueError, match='evolves_from'):
        architecture_value(bad_self, {'foundation', 'creator'})
    bad_extra = {**arch, 'workflows': [{**arch['workflows'][0], 'scheduler': 'auto'}]}
    with pytest.raises(ValueError, match='可选'):
        architecture_value(bad_extra, {'foundation', 'creator'})
