# ASL Workspace Desktop Shell（历史冻结壳）

> **当前状态：冻结为稳定历史壳（0.5.19）**
>
> 独立 Electron 打包 App 现阶段冻结为稳定历史参考实现，不再作为日常主力功能迭代入口。
> 后续演进全面聚焦 **Python CLI（`src/asl_harness`）+ DSH 原生插件（`plugins/dsh-asl-workspace`）+ 共享轻画板（`packages/asl-canvas`）**。

## 依赖边界

- 原先位于 `desktop/src/` 的共享 Mermaid 画板、图模型与 Markdown 组件已统一抽离到仓库共享包 `packages/asl-canvas/`；
- `desktop/` 与 `plugins/dsh-asl-workspace/` 均只从 `packages/asl-canvas/` 引用共享模块，不再反向跨目录依赖 `desktop/src/`；
- Python CLI 默认 Mermaid 校验已彻底解绑 Electron GUI 二进制（改为纯 Python 轻量确定性语法门控）；Electron 渲染器仅在显式设置 `ASL_HARNESS_MERMAID_MODE=electron` 时作为可选校验路径使用。

## 历史构建与验证命令（仅在需要维护历史壳时使用）

```bash
npm ci --prefix desktop
npm run build --prefix desktop
npm test --prefix desktop
```

总体架构与当前演进状态以 [docs/asl-architecture-views.md](../docs/asl-architecture-views.md) 为唯一真源。
