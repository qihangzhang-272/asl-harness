const fs = require("node:fs/promises");
const path = require("node:path");
const os = require("node:os");
async function exists(p) {
  try {
    await fs.access(p);
    return true;
  } catch {
    return false;
  }
}
async function existingDirectory(paths) {
  for (const location of paths) {
    if (!location) continue;
    try { if ((await fs.stat(location)).isDirectory()) return path.resolve(location); } catch {}
  }
}
async function nativeInventory(home = os.homedir(), env = process.env, mcp = null) {
  const codex = path.resolve(env.CODEX_HOME || path.join(home, ".codex"));
  const claude = path.resolve(env.CLAUDE_CONFIG_DIR || path.join(home, ".claude"));
  const dsh = path.join(home, ".dsh");
  const definitions = [
    {
      id: "codex-app",
      name: "Codex",
      directory: codex,
      file: path.join(codex, "config.toml"),
      skillRoot: path.join(home, ".agents", "skills"),
      scopes: ["project", "user"],
    },
    {
      id: "claude-code",
      name: "Claude Code",
      directory: claude,
      file: env.CLAUDE_CONFIG_DIR ? path.join(claude, ".claude.json") : path.join(home, ".claude.json"),
      skillRoot: path.join(claude, "skills"),
      scopes: ["project", "user"],
    },
    {
      id: "deepseek-harness",
      name: "DeepSeek Harness",
      directory: dsh,
      evidence: [path.join(dsh, "settings.yaml")],
      scopes: ["preset"],
    },
  ];
  const hosts = [];
  for (const definition of definitions) {
    const record = {
      ...definition,
      directoryFound: !!(await existingDirectory([definition.directory])),
      configured: false,
      connections: null,
    };
    const evidence = [definition.file, ...(definition.evidence || [])];
    if (definition.id === "claude-code") evidence.push(path.join(claude, "settings.json"));
    for (const file of evidence.filter(Boolean)) {
      try { if ((await fs.stat(file)).isFile()) { record.configured = true; break; } } catch {}
    }
    delete record.evidence;
    // Codex / Claude MCP parsing is shared with readiness through the Python core.
    if (mcp && ['codex-app', 'claude-code'].includes(definition.id)) {
      const sources = mcp.sources.filter(s => s.host === definition.id);
      record.connections = [...new Set(sources.flatMap(s => s.servers.map(server => server.name)))];
      record.mcpError = sources.find(s => s.error)?.error;
    }
    if (record.scopes.includes("user")) {
      try {
        const saved = JSON.parse(await fs.readFile(path.join(record.directory, ".asl", "user-mode.json"), "utf8"));
        if (saved.version === 1 && saved.host === record.id)
          record.userMode = saved.mode ? { mode: saved.mode, workspace: saved.environment, skills: Object.keys(saved.skills || {}).length, skillsDir: saved.skillRoot } : null;
      } catch {}
    }
    hosts.push(record);
  }
  const presets = [];
  const presetRoot = path.join(dsh, ".agent-presets");
  try {
    for (const entry of await fs.readdir(presetRoot, { withFileTypes: true }))
      if (
        entry.isDirectory() &&
        (await exists(path.join(presetRoot, entry.name, "agent.cordis.yml")))
      )
        presets.push({
          name: entry.name,
          path: path.join(presetRoot, entry.name),
          managed: await exists(path.join(presetRoot, entry.name, ".asl-preset-projection.json")),
        });
  } catch {}
  if (presets.length) hosts.find(h => h.id === "deepseek-harness").configured = true;
  return { hosts, presets, presetRoot, home, projects: mcp?.projects || [],
    mcpSources: mcp?.sources || [], mcpIssues: mcp?.issues || [], truncated: !!mcp?.truncated };
}
async function localSkillRoots(home = os.homedir(), env = process.env, projects = []) {
  const inventory = await nativeInventory(home, env);
  const roots = [
    { name: "通用技能", path: path.join(home, ".agents", "skills") },
    { name: "Codex", path: path.join(env.CODEX_HOME || path.join(home, ".codex"), "skills") },
    { name: "Claude Code", path: path.join(env.CLAUDE_CONFIG_DIR || path.join(home, ".claude"), "skills") },
    ...inventory.presets.map(p => ({ name: `DeepSeek · ${p.name}`, path: path.join(p.path, "skills") })),
    ...projects.flatMap(project => ['.agents/skills', '.codex/skills', '.claude/skills', 'skills'].map(dir => ({ name: `项目 · ${path.basename(project)}`, path: path.join(project, dir) }))),
  ];
  const unique = new Map();
  for (const item of roots) if (path.isAbsolute(item.path) && await existingDirectory([item.path])) {
    const key = await fs.realpath(item.path);
    if (!unique.has(key)) unique.set(key, item);
  }
  return [...unique.values()];
}
module.exports = { nativeInventory, existingDirectory, localSkillRoots };
