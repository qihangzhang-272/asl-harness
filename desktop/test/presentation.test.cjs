const { test } = require("node:test");
const assert = require("node:assert/strict");

test('Mode summaries reuse authored introductions without showing diagrams or headings',async()=>{
  const {modeSummary}=await import('../../packages/asl-canvas/src/presentation.mjs');
  assert.equal(modeSummary({document:'# 研究\n\n```mermaid\nflowchart LR\n```\n\n用于**来源核查**与研究。\n\n下一段。'}),'用于来源核查与研究。');
  assert.equal(modeSummary({document:'# 未写说明\n'}),'');
});

test('skill labels reuse unambiguous Mode wording and preserve raw skill content',async()=>{
  const {skillPresentation}=await import('../../packages/asl-canvas/src/presentation.mjs');
  const skill={id:'search',title:'Search',description:'MUST USE for search'};
  const catalog={modes:[{id:'research',architecture:{nodes:[{skill:'search',title:'网络检索',note:'核查公开来源。'}]}},{id:'writing',architecture:{nodes:[{skill:'search',title:'网络检索',note:'核查公开来源。'}]}}]};
  assert.deepEqual(skillPresentation(catalog,skill),{title:'网络检索',description:'核查公开来源。'});
  catalog.modes[1].architecture.nodes[0].note='寻找写作素材。';
  assert.equal(skillPresentation(catalog,skill).description,skill.description,'多种用途不能任意选择一种');
  assert.equal(skillPresentation(catalog,skill,'writing').description,'寻找写作素材。');
  assert.equal(skillPresentation({modes:[]},skill).title,'Search');
  assert.equal(skill.description,'MUST USE for search');
});

test('next steps identify the native Agent and the configured scope',async()=>{
  const {agentNextStep}=await import('../../packages/asl-canvas/src/presentation.mjs');
  assert.match(agentNextStep('Codex','project','/工作/研究项目'),/Codex.*研究项目.*新会话.*任务/);
  assert.match(agentNextStep('Claude Code','user'),/Claude Code.*新会话/);
  assert.match(agentNextStep('Codex','user',null),/Codex.*新会话/);
  assert.match(agentNextStep('DeepSeek Harness','preset'),/DeepSeek Harness.*选择此模式/);
});

test('configuration copy names the outcome rather than exposing preset jargon',async()=>{
  const {errorText,scopeLabel}=await import('../../packages/asl-canvas/src/presentation.mjs');
  assert.doesNotMatch(scopeLabel('preset','Writing'),/预设/);
  assert.match(errorText('Mode capital-markets-desk has an invalid definition'),/capital-markets-desk.*mode.yaml/);
  assert.doesNotMatch(errorText('DeepSeek preset output directory name must match [a-z0-9][a-z0-9-]*'),/预设/);
  const fs=require('node:fs'),path=require('node:path');
  for(const file of ['App.jsx','AgentPage.jsx'])assert.ok(!fs.readFileSync(path.join(__dirname,'../src',file),'utf8').includes('预设'),file);
});

test('all skills show one record per skill instead of repeating every work paradigm',async()=>{
  const {allSkillSection}=await import('../../packages/asl-canvas/src/presentation.mjs');
  const catalog={skills:[{id:'read'},{id:'write'}],modes:[{id:'one',skills:['read','write']},{id:'two',skills:['read']}]};
  assert.deepEqual(allSkillSection(catalog).skills,['read','write']);
  assert.equal(allSkillSection(catalog).title,'全部技能');
});

test('local Mode matching spans environments but never treats a name as source identity', async () => {
  const { matchLocalModes } = await import('../../packages/asl-canvas/src/presentation.mjs');
  const rows = [{id:'write', workspace:'/a', repository:'git@github.com:Author/Skills.git'},
    {id:'write', workspace:'/b', repository:'https://github.com/other/skills'},
    {id:'research', workspace:'/c', repository:'https://github.com/author/skills'}];
  const matches = matchLocalModes(rows, 'write', 'https://github.com/author/skills/');
  assert.equal(matches.length, 2);
  assert.equal(matches[0].sameSource, true);
  assert.equal(matches[1].sameSource, false);
});
test('restoration validates mode and skill against the selected local environment',async()=>{
  const {restoreView}=await import('../../packages/asl-canvas/src/presentation.mjs');
  const catalog={modes:[{id:'research',skills:['lookup']},{id:'writing',skills:['draft']}],skills:[{id:'lookup'},{id:'draft'}]};
  assert.deepEqual(restoreView(catalog,{mode:'writing',page:'skills',view:'list',skill:'draft',query:'中文'}),
    {mode:'writing',page:'skills',view:'list',skill:'draft',query:'中文',provider:'github-import',githubUrl:''});
  const stale=restoreView(catalog,{mode:'deleted',page:'modes',skill:'draft'});
  assert.equal(stale.mode,'');
  assert.equal(stale.skill,'');
  assert.equal(restoreView(catalog).mode,'', 'opening a library starts at its list');
  assert.equal(restoreView(catalog,{mode:'',page:'modes'}).mode,'', 'returning to the list survives reopening');
});

test('each actual skill is exactly one node and only authored links are shown', async () => {
  const { capabilityGroups, diagramForMode } = await import('../../packages/asl-canvas/src/presentation.mjs');
  const skills = [{ id: 'a', title: 'A', requires: [] }, { id: 'b', title: 'B', requires: ['a'] }];
  const mode = { id: 'm', title: '工作', capabilities: [{ title: '资料', skills: ['a', 'b'], icon: '🧠', color: '#123456' }],
    architecture: { nodes: [{skill:'a',title:'资料积累'}], edges:[{from:'a',to:'b',label:'参考'}] } };
  const groups = capabilityGroups(skills, mode.capabilities);
  assert.equal(groups[0].icon, '🧠');
  assert.equal(groups[0].color, '#123456');
  const graph = diagramForMode(mode, skills);
  assert.deepEqual(graph.nodes.map(n=>n.id), ['a','b']);
  assert.ok(graph.nodes.every(n=>n.id===n.data.skill.id));
  assert.equal(graph.nodes[0].data.title, '资料积累');
  assert.deepEqual(graph.edges.map(e=>[e.source,e.target,e.label]), [['a','b','参考']]);
  assert.match(graph.source, /n0 -->\|"参考"\| n1/);
  assert.equal((graph.source.match(/n\d+\["/g)||[]).length,2);
  const plain = diagramForMode({id:'m'}, skills);
  assert.equal(plain.nodes.length, 2);
  assert.equal(plain.edges.length, 0);
  assert.match(plain.source,/^block-beta\ncolumns 2/);
  assert.ok(diagramForMode({},[{id:'a',title:'M&A'}]).source.includes('M&A'));
});

test("skill categories retain inventory but never fabricate an architecture", async () => {
  const { capabilityGroups, diagramForMode, filterArchitecture } =
    await import("../../packages/asl-canvas/src/presentation.mjs");
  const skills = [
    { id: "a", title: "资料检索", description: "研究资料", requires: [] },
    { id: "b", title: "配图", description: "生成插画", requires: ["a"] },
    { id: "c", title: "未知技能", description: "custom", requires: [] },
  ];
  const mode = { id: "mode", title: "创作", skills: ["a", "b", "c"] };
  const groups = capabilityGroups(skills);
  assert.deepEqual(groups.flatMap((g) => g.skills.map((s) => s.id)).sort(), [
    "a",
    "b",
    "c",
  ]);
  assert.equal(diagramForMode(mode, skills).edges.length, 0);
  const architecture = {nodes:[{skill:'a',title:'资料'},{skill:'b'}],edges:[{from:'a',to:'b'}]};
  assert.deepEqual(filterArchitecture(architecture,new Set(['a'])),{nodes:[{skill:'a',title:'资料'}],edges:[]});
  assert.equal(architecture.nodes.length,2);
});

test('Mermaid receives branches, merges and cycles without executable user syntax', async () => {
  const {diagramForMode}=await import('../../packages/asl-canvas/src/presentation.mjs');
  const skills='abcd'.split('').map(id=>({id,title:id}));
  skills[0].title='"]\nclick n1 "https://evil"\n<script>';
  const edges=[{from:'a',to:'b'},{from:'a',to:'c'},{from:'b',to:'d'},{from:'c',to:'d'},{from:'d',to:'a'}];
  const diagram=diagramForMode({architecture:{edges}},skills);
  assert.equal(diagram.nodes.length,4);assert.equal(diagram.edges.length,5);
  assert.equal(diagram.source.split('\n').length,10);
  assert.ok(!diagram.source.includes('<script>'));
  assert.ok(!diagram.source.includes('\nclick'));
  assert.ok(!diagram.source.includes('style '));
});

test('native Mermaid projection retains the authored condition without creating extra nodes',async()=>{
  const {diagramForMode}=await import('../../packages/asl-canvas/src/presentation.mjs');
  const skills=[{id:'a',title:'研究'},{id:'b',title:'写作'}];
  const graph=diagramForMode({architecture:{edges:[{from:'a',to:'b',label:'研究材料',condition:'证据充分'}]}},skills);
  assert.match(graph.source,/研究材料 · 证据充分/);
  assert.equal(graph.nodes.length,2);
  const conditionOnly=diagramForMode({architecture:{edges:[{from:'a',to:'b',condition:'完成核验'}]}},skills);
  assert.match(conditionOnly.source,/完成核验/);
});

test("scope labels never confuse current user with a selected project", async () => {
  const { scopeLabel } = await import("../../packages/asl-canvas/src/presentation.mjs");
  assert.equal(scopeLabel("project", "我的文章"), "仅项目 · 我的文章");
  assert.equal(scopeLabel("user"), "我的所有项目");
  assert.equal(scopeLabel("preset", "创作"), "DeepSeek 中的工作模式 · 创作");
});
test("unclassified skills never receive keyword-inferred business categories", async () => {
  const { capabilityGroups } = await import("../../packages/asl-canvas/src/presentation.mjs");
  const groups = capabilityGroups([
    {
      id: "topic-research-deposition",
      title: "Topic Research",
      description: "研究公众号发布、视觉表达和排版资料",
      requires: [],
    },
  ]);
  assert.equal(groups[0].id, "unclassified");
});

test("skill format errors explain what to fix without hiding other errors", async () => {
  const { errorText } = await import("../../packages/asl-canvas/src/presentation.mjs");
  assert.equal(
    errorText("Skill product-analysis has invalid frontmatter"),
    "技能开头的名称和说明格式不完整，请保留原文顶部的 --- 信息区。",
  );
  assert.equal(errorText("文件已被修改，请刷新"), "文件已被修改，请刷新");
  assert.match(errorText("Skill qa-skill must declare matching name and description"), /请保留技能顶部的 name/);
});

test('paradigm selection renders only that skill subgraph with shared capability separate',async()=>{
  const {diagramForMode,skillSections,filterArchitecture}=await import('../../packages/asl-canvas/src/presentation.mjs');
  const skills=['search','a','b','c'].map(id=>({id,title:id}));
  const mode={id:'work',title:'Work',skills:skills.map(s=>s.id),architecture:{nodes:[],shared:['search'],paradigms:[
    {id:'one',title:'Research',description:'Research then analyze',skills:['a','b'],edges:[{from:'a',to:'b',label:'evidence'},{from:'b',to:'a',label:'question'}]},
    {id:'two',title:'Visual',description:'Explain an analysis',skills:['b','c'],edges:[{from:'b',to:'c',label:'brief'}]}]}};
  assert.deepEqual(diagramForMode(mode,skills,'two').nodes.map(n=>n.id),['b','c']);
  assert.equal(diagramForMode(mode,skills,'one').edges.length,2);
  assert.ok(!diagramForMode(mode,skills,'one').source.includes('search'));
  const sections=skillSections({modes:[mode],skills});
  assert.equal(sections.length,3);
  assert.deepEqual(sections.flatMap(s=>s.skills),['a','b','b','c','search']);
  const pruned=filterArchitecture(mode.architecture,new Set(['search','a']));
  assert.equal(pruned.paradigms.length,1);
  assert.deepEqual(pruned.paradigms[0].edges,[]);
  assert.equal(mode.architecture.paradigms.length,2);
});

test("manual categories override suggestions and deletion leaves unclassified skills", async () => {
  const { capabilityGroups, diagramForMode } = await import("../../packages/asl-canvas/src/presentation.mjs");
  const skills = [{ id: "writer", title: "写作", requires: [] }, { id: "search", title: "研究", requires: [] }];
  const categories = [{ title: "我的类别", skills: ["writer"] }, { title: "空类别", skills: [] }];
  const groups = capabilityGroups(skills, categories);
  assert.deepEqual(groups.map(g => g.title), ["我的类别", "空类别", "未分类"]);
  assert.deepEqual(capabilityGroups(skills, []).map(g => g.title), ["未分类"]);
  assert.equal(diagramForMode({ id: "m", title: "模式", capabilities: categories }, skills).edges.length, 0);
});

test("adding a discovered skill to another Mode reuses the local version unless replacement is explicit", async () => {
  const { adoptionRequest } = await import("../../packages/asl-canvas/src/presentation.mjs");
  const catalog = {
    skills: [{ id: "writer", fingerprint: "local-edits" }],
    modes: [{ id: "work", fingerprint: "mode-version", document: "# 工作", roots: ["search"],
      capabilities: [{ title: "写作", skills: [] }] }],
  };
  const form = { id: "writer", mode: "work", source: "/download/writer", origin: "https://github.com/example/repo", category: "写作", useExisting: true };
  assert.deepEqual(adoptionRequest(form, catalog), {
    operation: "mode.save", id: "work", expected: "mode-version", document: "# 工作",
    skills: ["search", "writer"], capabilities: [{ title: "写作", skills: ["writer"] }],
  });
  assert.throws(() => adoptionRequest({ ...form, mode: "" }, catalog), /选择.*Mode/);
  assert.deepEqual(adoptionRequest({ ...form, useExisting: false }, catalog), {
    operation: "skill.import", source: form.source, id: "writer", mode: "work",
    sourceOrigin: form.origin, category: "写作", expected: "local-edits",
  });
  const fresh = adoptionRequest({ ...form, id: "new-skill", useExisting: false,
    inspection: { status: "needs-review", reasons: ["含配套脚本"] } }, catalog);
  assert.equal(fresh.operation, "skill.import");
  assert.equal(fresh.mode, "work");
  assert.ok(!("expected" in fresh));
  assert.deepEqual(catalog.modes[0].capabilities[0].skills, []);
});
