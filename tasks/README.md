# Agent Harness 架构全景与开发任务索引

## 一、生产级 Agent 系统 7 大核心模块全景

一个完整的生产级 Agent 由 **7 大核心模块** 组成，本目录的全部 **17 个任务严格按模块顺序（M1 → M7）编排**；文末单列「重要性分级与刷题顺序表」供按优先级推进。

```text
                       ┌────────────────────────────┐
                       │   M6. 交互接入与事件驱动     │  事件流 SSE / 多轮交互 / 非阻塞HITL
                       └─────────────┬──────────────┘
                                     ▼
┌────────────────────┐ ┌────────────────────────────┐ ┌────────────────────┐
│ M2. 上下文工程模块  │◄┤ M5. 编排规划与状态运行时    │►│ M4. 模型网关适配层  │
│ 落盘/前缀/裁剪/Skill│  验证/熔断/中断/续跑/多Agent │  双协议/防泄漏/限流  │
└─────────┬──────────┘ └─────────────┬──────────────┘ └────────────────────┘
          │                          ▼
┌─────────▼──────────┐ ┌────────────────────────────┐ ┌────────────────────┐
│ M3. 记忆与知识(RAG) │ │ M1. 工具调用与执行沙盒      │ │ M7. 可观测与评估    │
│ 跨会话/防投毒/检索  │ │ 沙盒/契约/超时/调度/MCP     │ │ Trace/脱敏/轨迹Eval │
└────────────────────┘ └────────────────────────────┘ └────────────────────┘
```

| 模块 | 核心职责 | 对应任务编号 |
| :--- | :--- | :---: |
| **M1 · 工具调用与执行沙盒** | 路径沙盒、参数强校验、副作用分级、子进程硬超时回收、并发/串行调度、审批门控、MCP 与容器生命周期 | `01` – `05` |
| **M2 · 上下文工程与提示词治理** | 超长输出外部化与分段读、前缀缓存稳定、完整轮次裁剪、状态压缩、Skills 渐进披露、保缓存动作空间约束 | `06` – `08` |
| **M3 · 记忆与知识检索（RAG）** | 跨会话历史持久化、长期记忆防投毒守卫、工作区代码与文档混合检索及增量更新 | `09` |
| **M4 · 模型网关与推理适配** | 多厂商协议双向适配、内部思考防泄漏、精准重试边界、单机异步 RPM/TPM 双维限流 | `10` |
| **M5 · 编排规划与状态运行时** | 完成态自动验证闭环、多维死循环与预算熔断、协作式中断与一致性、WAL 崩溃续跑与原子落盘、显式规划与 Sub-Agent 隔离 | `11` – `14` |
| **M6 · 交互接入与事件驱动** | 结构化事件流总线、多轮交互入口、非阻塞 Freeze-and-Resume 人工介入与幂等回调 | `15` |
| **M7 · 可观测、离线评估与回放** | JSONL 父子 Span 树追踪、单调耗时与密钥脱敏、并发 Trace 排障、轨迹级确定性断言、L1/L2/L3 三级评测、物理盲评与多臂消融流水线、多轮 UserAgent 评测 | `16` – `17` |

---

## 二、一次完整 Tool Call 的 10 步生命周期

```text
[调用前]  1.工具暴露与约束 ─▶ 2.协议解析 ─▶ 3.参数校验与副作用分类 ─▶ 4.权限鉴权/人工审批
                                                                           │
[执行中]  7.沙盒与超时隔离 ◀─ 6.持久化意图与中断检查点 ◀─ 5.读写并发/串行调度 ◀┘
                │
[调用后]  8.分级重试与错误封装 ─▶ 9.输出卸载与完整轮次回填 ─▶ 10.Trace脱敏/死循环熔断/事实核验
```

| 阶段 | 环节名称 | 核心目标 | 对应任务 |
| :---: | :--- | :--- | :--- |
| 1 | 工具暴露与动作空间约束 | Skills 按需渐进披露防上下文膨胀；受限模式下保持工具定义稳定不破坏前缀缓存；MCP 命名防冲突 | [任务 05](05-mcp-and-sandbox-lifecycle/TASK.md) · [任务 08](08-progressive-skills-and-tool-masking/TASK.md) |
| 2 | 模型协议与参数解析 | OpenAI/Anthropic 工具调用双向适配、异常格式兜底、内部思考防泄漏 | [任务 10](10-model-adapter-and-retry-guard/TASK.md) |
| 3 | 入参强校验与副作用分级 | 执行前拦截缺参/错类型/多余未知字段；标注 `read_only / idempotent_write / non_idempotent_write` | [任务 02](02-tool-contract-and-side-effects/TASK.md) |
| 4 | 权限鉴权与审批门控（HITL） | 基于副作用与干净参数决定放行、模式拦截或挂起审批（同步或非阻塞 Freeze & Resume） | [任务 04](04-tool-scheduler-and-approval/TASK.md) · [任务 08](08-progressive-skills-and-tool-masking/TASK.md) · [任务 15](15-event-stream-and-async-hitl/TASK.md) |
| 5 | 单轮多工具调度编排 | 连续只读受控并发（单失败隔离、保序回填），遇写工具严格串行屏障 | [任务 04](04-tool-scheduler-and-approval/TASK.md) · [任务 13 Part 2](13-crash-recovery-and-pivot/TASK-part2.md) |
| 6 | 持久化意图与中断检查点 | 调用前落盘 `PENDING` + `idempotency_key` 防崩溃重放；执行前后检查抢占优雅早停 | [任务 12](12-session-interruption-and-consistency/TASK.md) · [任务 13 Part 1](13-crash-recovery-and-pivot/TASK-part1.md) |
| 7 | 执行期沙盒与资源隔离 | 工作区文件路径沙盒、子进程硬超时与进程树回收、容器隔离基线、关键文件崩溃写保护 | [任务 01](01-file-path-sandbox/TASK.md) · [任务 03](03-subprocess-timeout/TASK.md) · [任务 05](05-mcp-and-sandbox-lifecycle/TASK.md) · [任务 13 Part 1](13-crash-recovery-and-pivot/TASK-part1.md) |
| 8 | 分级重试与统一错误封装 | 仅只读允许退避重试，非幂等写超时报 `status_unknown`；普通异常统一转结构化观测且不吞取消信号 | [任务 02](02-tool-contract-and-side-effects/TASK.md) · [任务 04](04-tool-scheduler-and-approval/TASK.md) |
| 9 | 输出治理与上下文回填 | 超长结果外部化落盘 + 头尾预览 + 分段读；裁剪保持工具调用与结果完整配对 | [任务 06](06-artifact-offload-and-paging/TASK.md) · [任务 07](07-context-prefix-trim-and-state/TASK.md) |
| 10 | 追踪、熔断与事实核验 | 父子 Span 树 + 脱敏；重复/乒乓/连错熔断；完成前核验工具回执与环境产物 | [任务 11](11-completion-verifier-and-loop-breaker/TASK.md) · [任务 16](16-trace-and-trajectory-eval/TASK.md) |

---

## 三、全部任务目录（严格按 Agent 7 大模块顺序编排）

> 目录约定：每个任务独立一个目录，包含：
> - `TASK.md`（任务 13 为 `TASK-part1.md` / `TASK-part2.md`）：纯考题需求说明（喂给辅助开发 Agent 时请**只让它读 `TASK.md`**）。
> - `NOTES.md`：对应任务的课前理论知识与个人笔记区。
> - `DEBRIEF.md`：任务通关后的体系化深度复盘手册。

### 任务驱动学习与笔记归档约定

按「实践前梳理 → 动手实践 → 证据复盘」推进。每个任务的课前材料统一维护在该任务目录的 `NOTES.md`，沿用已有文件名，不另建 `Note.md` 或重复版本。

- **Gemini**：结合《深入理解 AI Agent》《深入理解 AI Infra》《DDIA》《System Design Interview》，梳理任务相关的跨书、跨章节理论、机制与适用边界。
- **Codex**：调研真实生产系统与主流框架的公开工程实践，说明选择依据、代价、替代方案及任务映射，并附官方来源。
- **合并方式**：讲解后将两部分去重整合进对应 `NOTES.md`，纠偏同步改入正文；协调单一写入方，保留已有个人笔记与踩坑记录。
- **建议内容**：任务定位与验收边界、四书关联、核心理论、跨书因果链、生产案例与策略权衡、实践检查点、自检题、参考来源、个人记录。
- **事实与进度**：区分任务硬要求、工程建议、设计算例和已做事实。资料归档不等于任务通过或知识已掌握；正式实践复盘沿用该任务 `DEBRIEF.md`，与 `NOTES.md` 互链。

任务 02 的本轮合并材料见 [工具契约与副作用笔记](02-tool-contract-and-side-effects/NOTES.md)。其中第五节已补齐异常隔离与取消传播的分析主线、基础执行概念和四项工程实践详细讲解，并同步纠正超时、清理和并发交接的边界表述；资料整理不改变任务验收状态。后续任务按学习进度逐个补充，不提前填入未开展的实践结果。

任务 04 的课前材料见 [工具调度器与权限审批门控笔记](04-tool-scheduler-and-approval/NOTES.md)，已合并四书理论、当前调用链、官方生产实践与策略权衡，并附验收检查清单和自检题；实践与通关状态尚未改变。

任务 03 的课前材料见 [子进程硬超时与资源回收笔记](03-subprocess-timeout/NOTES.md)，从进程、管道与回收基础出发，沿启动、输出读取、超时终止和复用串联四书理论与生产实践；包含源码核对、平台边界、验收检查清单与自检题，当前为已备课、实践待做。

任务 05 的课前材料见 [MCP 连接生命周期与容器沙盒隔离加固笔记](05-mcp-and-sandbox-lifecycle/NOTES.md)，先补齐 MCP 传输/AnyIO 取消作用域、Linux 容器内核原语与 Shell/TTY 语义，再沿 MCP 连接与容器沙盒两条生命周期串联四书理论、源码静态核对、官方生产实践与多实例分布式映射；包含验收检查清单与自检题，当前为已备课、实践待做。

### M1 · 工具调用与执行沙盒（`01` – `05`）

| 编号 | 任务名称 | 题目说明 | 任务笔记 | 深度复盘 |
| :---: | :--- | :--- | :--- | :--- |
| 01 | 文件路径沙盒防御 | [TASK.md](01-file-path-sandbox/TASK.md) | [NOTES.md](01-file-path-sandbox/NOTES.md) | [DEBRIEF.md](01-file-path-sandbox/DEBRIEF.md) |
| 02 | 工具契约强校验、错误观测与副作用分级 | [TASK.md](02-tool-contract-and-side-effects/TASK.md) | [NOTES.md](02-tool-contract-and-side-effects/NOTES.md) | 待通关 |
| 03 | 子进程硬超时与资源回收 | [TASK.md](03-subprocess-timeout/TASK.md) | [NOTES.md](03-subprocess-timeout/NOTES.md) | 待通关 |
| 04 | 工具调度器与权限审批门控 | [TASK.md](04-tool-scheduler-and-approval/TASK.md) | [NOTES.md](04-tool-scheduler-and-approval/NOTES.md) | 待通关 |
| 05 | MCP 连接生命周期与容器沙盒隔离加固 | [TASK.md](05-mcp-and-sandbox-lifecycle/TASK.md) | [NOTES.md](05-mcp-and-sandbox-lifecycle/NOTES.md) | 待通关 |

### M2 · 上下文工程与提示词治理（`06` – `08`）

| 编号 | 任务名称 | 题目说明 | 任务笔记 | 深度复盘 |
| :---: | :--- | :--- | :--- | :--- |
| 06 | 超长工具输出落盘与分段读取 | [TASK.md](06-artifact-offload-and-paging/TASK.md) | [NOTES.md](06-artifact-offload-and-paging/NOTES.md) | 待通关 |
| 07 | 上下文前缀稳定、完整轮次裁剪与状态压缩 | [TASK.md](07-context-prefix-trim-and-state/TASK.md) | [NOTES.md](07-context-prefix-trim-and-state/NOTES.md) | 待通关 |
| 08 | Skills 渐进披露与动作空间约束 | [TASK.md](08-progressive-skills-and-tool-masking/TASK.md) | [NOTES.md](08-progressive-skills-and-tool-masking/NOTES.md) | 待通关 |

### M3 · 记忆与知识检索（`09`）

| 编号 | 任务名称 | 题目说明 | 任务笔记 | 深度复盘 |
| :---: | :--- | :--- | :--- | :--- |
| 09 | 跨会话记忆持久化、防投毒更新与工作区混合检索 | [TASK.md](09-memory-and-hybrid-rag/TASK.md) | [NOTES.md](09-memory-and-hybrid-rag/NOTES.md) | 待通关 |

### M4 · 模型网关与推理适配（`10`）

| 编号 | 任务名称 | 题目说明 | 任务笔记 | 深度复盘 |
| :---: | :--- | :--- | :--- | :--- |
| 10 | 多协议模型适配、输出防泄漏与重试限流边界 | [TASK.md](10-model-adapter-and-retry-guard/TASK.md) | [NOTES.md](10-model-adapter-and-retry-guard/NOTES.md) | 待通关 |

### M5 · 编排规划、运行时控制与状态恢复（`11` – `14`）

| 编号 | 任务名称 | 题目说明 | 任务笔记 | 深度复盘 |
| :---: | :--- | :--- | :--- | :--- |
| 11 | 完成态自动验证闭环与多维死循环熔断 | [TASK.md](11-completion-verifier-and-loop-breaker/TASK.md) | [NOTES.md](11-completion-verifier-and-loop-breaker/NOTES.md) | 待通关 |
| 12 | 多任务协作式中断与会话状态一致性 | [TASK.md](12-session-interruption-and-consistency/TASK.md) | [NOTES.md](12-session-interruption-and-consistency/NOTES.md) | 待通关 |
| 13 | 工作流崩溃断点续跑 + 临时需求变更 | [Part 1](13-crash-recovery-and-pivot/TASK-part1.md) · [Part 2](13-crash-recovery-and-pivot/TASK-part2.md) | [NOTES.md](13-crash-recovery-and-pivot/NOTES.md) | 待通关 |
| 14 | 显式计划持久化、步骤失败重规划与 Sub-Agent 隔离 | [TASK.md](14-planning-and-subagent-isolation/TASK.md) | [NOTES.md](14-planning-and-subagent-isolation/NOTES.md) | 待通关 |

### M6 · 交互接入与事件驱动（`15`）

| 编号 | 任务名称 | 题目说明 | 任务笔记 | 深度复盘 |
| :---: | :--- | :--- | :--- | :--- |
| 15 | 结构化事件流与非阻塞人工介入（Freeze & Resume） | [TASK.md](15-event-stream-and-async-hitl/TASK.md) | [NOTES.md](15-event-stream-and-async-hitl/NOTES.md) | 待通关 |

### M7 · 可观测、离线评估与回放（`16` – `17`）

| 编号 | 任务名称 | 题目说明 | 任务笔记 | 深度复盘 |
| :---: | :--- | :--- | :--- | :--- |
| 16 | 结构化执行追踪与轨迹级评估器 | [TASK.md](16-trace-and-trajectory-eval/TASK.md) | [NOTES.md](16-trace-and-trajectory-eval/NOTES.md) | 待通关 |
| 17 | 三级评测（L1/L2/L3）、去偏物理盲评与多臂消融评估流水线 | [TASK.md](17-ablation-blind-eval-pipeline/TASK.md) | [NOTES.md](17-ablation-blind-eval-pipeline/NOTES.md) | 待通关 |

---

## 四、重要性分级与推荐推进顺序表

> 上表按**系统架构模块**编号；实际推进训练时，请按下方重要性分级执行，优先把 **11 个 `P0` 核心任务**全部打通。

### `P0` · 核心必做（11 题：Agent Harness 岗位底座 + 实战机试核心）

| 推荐顺序 | 任务编号 | 所属模块 | 任务名称 | 依赖与定位 | 状态 |
| :---: | :---: | :---: | :--- | :--- | :---: |
| 1 | **01** | M1 工具沙盒 | 文件路径沙盒防御 | 物理文件边界底线 | ✅ 已完成 |
| 2 | **02** | M1 工具沙盒 | 工具契约强校验、错误观测与副作用分级 | `04` / `13` 核心前置契约 | 📝 已备课 |
| 3 | **03** | M1 工具沙盒 | 子进程硬超时与资源回收 | `04` 超时与资源隔离前置 | 📝 已备课；实践待做 |
| 4 | **04** | M1 工具沙盒 | 工具调度器与权限审批门控 | 并发读 / 串行写 / 审批 / 分级重试 | 📝 已备课；实践待做 |
| 5 | **06** | M2 上下文工程 | 超长工具输出落盘与分段读取 | 保护上下文入口不爆窗口 | 待做 |
| 6 | **07** | M2 上下文工程 | 上下文前缀稳定、完整轮次裁剪与状态压缩 | KV Cache 稳定 + 防协议 400 | 待做 |
| 7 | **10** | M4 模型网关 | 多协议模型适配、输出防泄漏与重试限流边界 | 推理层双协议 + 防误重试 + RPM/TPM 限流 | 待做 |
| 8 | **11** | M5 运行时控制 | 完成态自动验证闭环与多维死循环熔断 | 单 Agent 闭环验收与成本止损 | 待做 |
| 9 | **16** | M7 可观测评估 | 结构化执行追踪与轨迹级评估器 | JSONL Trace/Span + 脱敏 + 首错归因（为并发/恢复提供黑匣子） | 待做 |
| 10 | **12** | M5 运行时控制 | 多任务协作式中断与会话状态一致性 | 并发抢占 + 延迟提交 + 版本一致性 | 待做 |
| 11 | **13** | M5 运行时控制 | 工作流崩溃断点续跑 + 临时需求变更 | 全真 4.5h 压轴模拟（WAL + 原子落盘 + 中途改需求） | 待做 |

### `P1` · 重要进阶（2 题：长程专业化、缓存优化与高区分度评估流水线）

| 任务编号 | 所属模块 | 任务名称 | 定位 |
| :---: | :---: | :--- | :--- |
| **08** | M2 上下文工程 | [Skills 渐进披露与动作空间约束](08-progressive-skills-and-tool-masking/TASK.md) | 动态能力按需加载 + 不破坏前缀缓存的细粒度 Tool Masking |
| **17** | M7 可观测评估 | [三级评测（L1/L2/L3）、去偏物理盲评与多臂消融评估流水线](17-ablation-blind-eval-pipeline/TASK.md) | L2 触发质量 + L3 三臂消融与物理盲评 + D/N/X/F 区分度 + 多轮 UserAgent 仿真评测 |

### `P2` · 大系统扩展（4 题：完整平台版图，考前掌握架构与源码缺陷，考后按需实战）

| 任务编号 | 所属模块 | 任务名称 | 定位 |
| :---: | :---: | :--- | :--- |
| **05** | M1 工具沙盒 | MCP 连接生命周期与容器沙盒隔离加固 | 远端 MCP 故障隔离 + per-session 容器沙盒安全基线 |
| **09** | M3 记忆检索 | 跨会话记忆持久化、防投毒更新与工作区混合检索 | 跨会话状态与长期记忆治理 + 本地混合检索 |
| **14** | M5 运行时规划 | 显式计划持久化、步骤失败重规划与 Sub-Agent 隔离 | 长链路 Plan 状态机持久化 + 子 Agent 上下文与取消隔离 |
| **15** | M6 交互事件流 | 结构化事件流与非阻塞人工介入（Freeze & Resume） | 流式事件总线 + 非阻塞挂起恢复人工交互 |

---

## 五、测试运行环境

所有功能测试与验证均在容器内可重复运行（无需真实外部 LLM API Key）：

```bash
docker exec openmanus-dev pytest -q <test_path>
```
