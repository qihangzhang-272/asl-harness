# `@asl/canvas`

ASL Harness 共享轻量画板与 Markdown 呈现包。

- 供 `plugins/dsh-asl-workspace`（DSH 原生工作区插件，当前主战场）与冻结中的 `desktop/`（历史 Electron 壳）共同引用；
- 消除 DSH 插件对 `desktop/src/` 的反向跨目录硬耦合；
- 纯 `.mjs` 图模型与解析模块（`mermaid-document.mjs`、`mermaid-structure.mjs`、`mode-diagrams.mjs`、`graph-model.mjs`、`presentation.mjs`、`mermaid-controls.mjs`、`diagram-evolution.mjs` 等）保持零外部运行时依赖，可直接被 Node 测试与构建链路消费。
