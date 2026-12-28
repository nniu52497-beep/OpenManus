# 任务 16：结构化执行追踪与轨迹级评估器

## 涉及模块
- 新建 `app/observability/tracer.py`
- 新建 `app/eval/trajectory_eval.py`
- `app/agent/base.py`
- `app/agent/toolcall.py`

## 需求说明
为 Agent 补齐结构化父子层级执行追踪（带敏感信息脱敏与准确耗时统计），并建设基于轨迹的离线确定性评估与失败归因能力。

## 功能要求
1. **结构化 JSONL 追加 Trace / Span 树**：
   - 每次运行生成唯一 `trace_id`，并为运行、单步、LLM 调用、工具调用、验证等节点记录带父子关系（`span_id` / `parent_span_id`）的独立 JSON 行；
   - 追加落盘至本地 `.jsonl` 文件，多次运行不覆盖历史记录；每行至少包含：`trace_id`、`span_id`、`parent_span_id`、`session_id`、`step`、`event`、`tool`、`latency_ms`、`tokens`、`status`、`tags`；
   - `latency_ms` 耗时统计必须准确非负，不受系统日历时间调整（如时间回拨）干扰；
   - 落盘前必须自动递归脱敏密钥类敏感信息（如 `api_key`、`authorization`、`Bearer ...`、`sk-...` 等），严禁明文进入轨迹文件。
2. **轨迹级确定性评估、并发排障与失败归因**：
   - 能够完整聚合模型分多条消息吐出的最终输出，避免因多段输出拆分导致评估截断漏判；
   - 支持按 `session_id` 与时间窗口查询并发重叠的多条 Trace，检测执行时间倒挂及后续轮次 Prompt 输入中是否存在过期旧任务回复导致的上下文污染；
   - 支持基于 Trace 轨迹执行确定性规则断言（如禁用/越权工具零调用、必经工具顺序、步数与 Token 上限等）；
   - 当轨迹校验未通过时，能够定位并报告整条轨迹中的**首个出错/违规步骤**（包含步骤号、`span_id`、工具名与原因）；
   - 提供结构化裁判输出解析器，强制校验结果字段（如 `verdict` 与非空 `evidence`），支持格式错误自动纠错重试，重试后仍无法解析时显式返回 `PARSE_ERROR` 状态，不得静默伪装为通过或失败。
