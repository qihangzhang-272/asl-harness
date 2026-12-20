---
asl_wep_version: "0.4.0"
status: current
authority: "asl-harness/docs/ (唯一协议与架构真源)"
---

# ASL-WEP v0.4 协议契约与 Agent 管理接口边界

> **唯一协议真源声明**：本文件收编整合了原独立 `asl-protocol` 仓库中仍具价值的核心文件协议（`SPEC.md` 与 `agent-management-interface.md`），并与 `asl-harness` 当前演进实现对齐。架构总览、实现边界与验收状态统一维护在 [ASL 总体架构与专项视图](asl-architecture-views.md)；具体 CLI 命令及字段以 `asl-harness cli.describe` 为准。外部 `asl-protocol` 仓库已可归档冻结，不再作为并行真源。

---

## 1. 范围与核心原则

ASL-WEP（Agent Skill Library Workspace Evolution Protocol）定义一个人如何把外部或自研能力本地化为完整 Skill，再用 Mode 组织成可投影到 **Codex App、Claude Code 与 DeepSeek Harness** 的个人工作环境。

- **轻量文件协议，而非第二调度器**：Harness 只负责扫描、协议校验、依赖闭包解析、确定性门禁与宿主投影；不提供第二 Agent Loop、后台调度器、事件总线、运行态日志（`.asl/runs`）或远程 Registry。当前 Host Agent 始终是唯一执行者。
- **多样化、可培养的多 Workflow**：支持在同一 Mode 下从 1 条核心工作流起步，随实战反馈逐步培养多条具名可选 Workflow（分支与变体），绝不把所有任务锁死进单一僵化线性管道。

---

## 2. 基本对象边界

| 对象 | 责任 |
| --- | --- |
| Goal | 用户本次真正想得到的结果；留在对话与项目产物，不新增协议文件 |
| Harness Environment | 个人本地维护的完整 AI 工作环境，也是 Git 管理的运行真源 |
| Profile | 跨 Mode 长期身份、明确偏好与治理边界（`PROFILE.md`）；保持精简 |
| Skill | 唯一业务能力单位；完整目录包，可独立阅读、执行、评价与修改 |
| Mode | 面向长期工作场景的能力可见面、多 Workflow 组织与上下文边界 |
| Harness | 确定性校验、依赖解析、Mermaid 语法门控与可重建宿主投影 |
| Case | 一次真实任务的输入、过程材料与交付产物；不强制建同名目录 |

---

## 3. Environment 目录布局

```text
environment/
├── WORKSPACE.md        # 人机共读的总体能力地图（受管视图可确定性刷新）
├── PROFILE.md          # 精简的显式个人上下文与长期边界
├── skills/             # 正式能力池；每项 Skill 只保存一份本地真源
├── modes/              # Mode 定义（只引用与组织 Skill，不复制 Skill 正文）
├── workflows/          # 可选；跨 Mode 共享的声明式工作流参考文档（非运行态；纳入 workspace.validate 与 environment.catalog，不随单 Mode 投影或便携导出）
├── candidates/         # 培养区：来源或方向未定的候选能力（不进入活动面）
├── trials/             # 培养区：完整隔离试用的 Skill 包（不自动晋升）
├── feedback/           # 用户明确表达的长期反馈记录
└── archive/            # 显式归档的旧 Skill / Mode / 记录
```

红线约束：
1. 拒绝旧活动遗留面：`workspace.yaml` 与 `.asl/runs` 均触发 `LEGACY_LAYOUT_PRESENT`；允许可选的声明式 `workflows/` 目录，但同样受 Secret、生成缓存与 Mermaid 校验约束。
   - **Environment 根级 `workflows/` 生命周期与分发边界**：用于存放跨 Mode 共享的工作流参考文档与方法说明；纳入 `workspace.validate`（Secret / 缓存 / Mermaid 扫描）与 `environment.catalog` 可见性（只读模式下对坏条目或 Secret 做 `issues` 隔离）；**明确不随单个 Mode 投影到宿主，也不随单个 Mode 的 `mode.export` / `mode.import` 便携包导出**。
2. Secret 文件（`.env`、`.env.*` 除 `.env.example` 外、`id_rsa`、`id_ed25519`、`.key`/`.pem`/`.p12`/`.pfx`）禁止进入活动 Environment，触发 `SECRET_FILE_PRESENT`。
3. 缓存与依赖目录（`__pycache__`、`node_modules`、`.pytest_cache`、`.mypy_cache`、`.ruff_cache`）由统一过滤模块 `fs_filter.py` 识别并告警，不纳入包指纹或投影副本。

---

## 4. Skill Package 契约

```text
skills/<skill-id>/
├── SKILL.md            # 必填：YAML frontmatter (name == 目录名, description 非空) + 正文
├── SOURCE.md           # 必填：包含 # Source 标题与非空 - Origin: ...
├── references/         # 可选：按需读取的参考资料
├── scripts/            # 可选：确定性执行脚本
└── assets/             # 可选：模板与资源
```

- **硬依赖声明（`metadata.asl.requires`）**：
  ```yaml
  metadata:
    asl:
      requires:
        - agent-reach
  ```
  `requires` 声明目标 Host 还必须发现的正式本地 Skill ID 列表；必须在当前 `skills/` 内闭合且无环，不表示执行顺序或授权。
- **运行依赖**：外部 MCP、CLI、环境变量名称与检查方式留在责任 Skill 的 `SKILL.md` / `SOURCE.md` 中，不得保存密钥或本机私有绝对路径；安装、登录与权限继续由宿主原生机制负责。

---

## 5. Mode Package 与多 Workflow 架构（`asl-wep/v0.4.0`）

```text
modes/<mode-id>/
├── MODE.md             # 场景边界、工作方式与原生 Mermaid 关系图（图示真源）
├── mode.yaml           # 机器读取的最小 Mode 投影与多 Workflow 架构定义
└── workflows/          # 可选：该 Mode 下的声明式 Workflow 说明文档（纳入 Mode sourceFingerprint、host.verify 漂移检测、environment.catalog / mode.files、Mermaid 校验、宿主 Mode 指令列表与 mode.export/import 便携包）
```

`mode.yaml` 最小契约（统一采用 `apiVersion: asl-wep/v0.4.0`，已移除历史 `v0.3.0` 兼容分支）：

```yaml
apiVersion: asl-wep/v0.4.0
kind: ModeProjection
metadata:
  id: creator-studio
spec:
  skills:
    - agent-reach
    - wechat-layout
  architecture:
    shared: [agent-reach]
    workflows:
      - id: core-article
        title: 核心长文主链
        kind: core
        description: 从选题核对到成稿排版的核心工作流；按需调用通用检索。
        entry_criteria: 需要发布完整深度长文
        outputs: [01-outline.md, final-article.md]
        checkpoints: [核对事实来源, 完成排版预览]
        skills: [wechat-layout]
        edges: []
```

- **一等公民 `workflows` 与兼容字段 `paradigms`**：
  - `spec.architecture` 必须包含 `shared` 与 `workflows`（完全向后兼容既有 `v0.4` Mode 使用的 `paradigms` 键，但两者不可在同一 Mode 中同时出现）。
  - Mode 闭包中的所有 Skill 必须被 `shared` 或至少一条 Workflow 覆盖，且 `shared` 与各 Workflow 成员互斥。
  - 每条 Workflow 必填 `id`、`title`、`description`、`skills`、`edges`；可选业务语义字段：
    - `kind`：`core`（核心主链）| `variant`（演化变体）| `optional`（可选场景流）
    - `entry_criteria`：适用入口条件（非空字符串或字符串列表）
    - `outputs`：阶段产物契约（非空字符串或字符串列表）
    - `evolves_from`：由同一 Mode 下哪条 Workflow 演化而来（必须引用已存在的其他 Workflow ID）
    - `checkpoints`：质量检查点（非空字符串或字符串列表）
  - `edges` 每项必填 `from`、`to`、`label`，可选 `condition`、`sourceHandle`、`targetHandle`；支持分支、汇合与反馈环，仅供人与 Host 理解，不由 Harness 自动执行。
  - `nodes`（可选显示覆盖）与 `layout`（可选视图坐标，有限数字且绝对值 ≤ 100000）仅用于展示，不定义执行逻辑。

---

## 6. Host 投影与确定性 Hooks

| Host ID | 宿主 | Skill 发现面 | 规则入口 |
| --- | --- | --- | --- |
| `codex-app` | Codex App | `.agents/skills/` | `AGENTS.md` |
| `claude-code` | Claude Code | `.claude/skills/` | `CLAUDE.md` |
| `deepseek-harness` | DeepSeek Harness | `.dsh/skills/` 或 Agent Preset `skills/` | `AGENTS.md` 或 Preset `persona` |

- 投影是可删除、可重建的生成视图，包含精简 Profile、Mode 边界、多 Workflow 声明与完整 Skill 依赖闭包；不覆盖用户原有指令块，只维护受管标记区域。
- 确定性 Hooks 仅调用 `state`、`workspace.validate`、`host.verify` 等机械检查，不搜索能力、不评价业务质量、不替代宿主原生权限确认。

---

## 7. Agent 管理接口与写入门控边界

1. **同源入口**：UI（DSH 原生插件与共享画板 `packages/asl-canvas`）与 Agent 共用同一 `asl-harness` CLI，先通过 `cli.describe` 与 `environment.catalog` 读取最新契约与指纹。
2. **指纹与协作锁**：所有更新必须携带读取时的 `expected` 指纹，过期拒绝覆盖；受控写入通过合作式写锁串行化，避免污染仓库根目录。锁目录解析优先级：`ASL_HARNESS_LOCK_DIR` > 当前用户运行时缓存目录（Windows：`%LOCALAPPDATA%/asl-harness/locks`；POSIX：`$XDG_CACHE_HOME/asl-harness/locks` 或 `~/.cache/asl-harness/locks`）> 系统临时目录回退。当锁目录路径被普通文件占坑或不可写时，明确返回 `LOCK_DIR_UNAVAILABLE` 并附精确路径与原因。
3. **轻量确定性 Mermaid 门控**：含 Mermaid 的文档保存默认执行内置纯 Python 轻量语法校验（毫秒级、零 Electron GUI 进程、零 Crashpad 风险），可靠拦截空图、未闭合代码块、未知图头、悬空连线、断块及非法语句，同时完整兼容 `%% asl-layout` / `%% asl-bind` 注释。完整 Electron 离线渲染仅作为显式 opt-in（`ASL_HARNESS_MERMAID_MODE=electron`），不作为 CLI 默认阻断门禁。
4. **授权边界**：组织 Mode 不等于授权修改 Skill 正文、脚本或资料；修改 Skill 内容前须在当前 Host 向用户说明具体文件与影响并获明确确认。发布、付费、登录、删除与外部写入仍归当前 Host 原生授权边界。
