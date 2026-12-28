# 任务 02 实战复盘｜工具契约、错误观测与副作用分级

[考题](TASK.md) · [课前笔记](NOTES.md) · [任务索引](../README.md) · [任务 01 复盘](../01-file-path-sandbox/DEBRIEF.md)

> 2026-12-23 · OpenManus / loggerhead · M1 工具调用与执行沙盒
>
> **本轮结论**　按约定的 `ToolCollection.execute` 和 `execute_all` 两个入口验收，三项核心要求有实现和回归测试支持。Pi 在重建后的 `openmanus-dev` 中运行 Task 02，得到 **66 passed**。与 Task 01 合跑及调整顺序复跑均为 **94 passed，14 warnings**。
>
> **证据范围**　测试结论取自 Pi 的实际 pytest 输出。源码分析对照 Git 基线 `3309bf4` 与本次工作区，包含未提交文件。直接调用工具的 `execute`、真实远端集成和全仓库回归不在这组结果内。

这次最值得记住的是两个 Review 问题。**看到失败时，底层工具到底执行了几次？调用方拿到失败以后，下一行会做什么？** 第一个问题发现了编辑器的执行时机错误，第二个问题发现了 Agent 可能提前结束。

- **面试前速读**　[验收条件](#contract) → [真实测试记录](#evidence) → [90 秒答辩](#interview)
- **重做一次 Review**　[找入口](#calls) → [追踪缺参](#validation) → [追踪错误返回](#failure) → [检查副作用与取消](#effects)
- **准备下一题**　[怎样指挥 Pi](#prompt) · [教材与简历项目](#practice)

<a id="contract"></a>

## 1. 从一条不完整的调用理解整道题

假设模型要创建文件，选择 `str_replace_editor` 并发出以下参数。为便于讨论，假设路径位于允许的工作区，目标尚不存在。

```json
{"command": "create", "path": "/workspace/demo.txt"}
```

JSON 可以解析，命令存在，路径类型也正确。但创建文件需要提供 `file_text`。现在沿着一次调用的时间顺序做三个判断。

1. **执行前能否判断请求无效？** 仅凭参数就能确定缺字段。应在底层 `execute` 之前拒绝，连文件是否存在都无须查询。
2. **失败后需要反馈什么？** 程序要区分参数错误、业务拒绝和执行异常。模型要知道下一次应补哪个字段。原样重放仍然缺字段，因此 `retryable=False`，模型仍可补参后发起新的调用。
3. **补全参数后若发生超时，可以再发一次吗？** 这次可能已经进入写文件逻辑。仅凭调用方没等到响应，无法判断是否已经写入。相同的错误表现可能对应不同的执行结果。

这三件事对应 [TASK.md](TASK.md) 的入参校验、结构化错误和副作用分级。任务 01 处理文件访问范围，任务 02 进一步决定调用是否合法、失败怎样传递，以及后续系统需要什么证据才能决定如何恢复。

| 场景 | 应观察到的行为 | 只看返回值容易漏掉什么 |
| --- | --- | --- |
| 缺字段、类型错、多余字段 | 返回相应错误，底层执行 0 次 | 已经进入工具，随后才被业务逻辑拒绝 |
| 合法调用 | 保留原结果，执行 1 次 | 所有输入都被拒绝，或一次请求执行多次 |
| 工具内部抛普通异常 | 已执行 1 次，得到非空结构化错误 | 把执行中故障误归为入参错误 |
| 异步任务取消 | 等待者收到 `CancelledError` | 返回普通失败会丢失上层停止任务的意图 |
| 工具未声明副作用 | 默认 `non_idempotent_write` | 缺少依据时误判为可安全重试 |
| 特殊工具调用失败 | 非法 `terminate` 不令 Agent 结束 | 工具层结果正确，调用方状态仍然错误 |

前五行来自题面和本轮验收约定，最后一行来自阅读调用方后追加的兼容性要求。具体校验库、错误码命名、动态分类方式和重试策略由开发者决定。本轮仅提供重试判断所需的信息，没有实现自动重试循环。

<a id="calls"></a>

## 2. 怎样从陌生项目里找到真实调用链

### 2.1 先分清工具定义和工具执行

模型请求发出前，[`ToolCallAgent.think`](../../app/agent/toolcall.py#L48) 把 `available_tools.to_params()` 交给模型。[`ToolCollection.to_params`](../../app/tool/tool_collection.py#L22) 遍历工具，[`BaseTool.to_param`](../../app/tool/base.py#L181) 输出名称、描述和参数定义。到这里还没有某一次调用的具体参数可供检查。

模型给出决定后，程序才拿到实际的 `arguments`。沿着一次普通调用往下读，当前主路径如下。

```text
ToolCallAgent.act                         app/agent/toolcall.py
  -> execute_tool(command)
     -> json.loads(command.function.arguments or "{}")
     -> available_tools.execute(name=name, tool_input=args)
        -> tool_map.get(name)             app/tool/tool_collection.py
        -> check isinstance(tool_input, dict)
        -> _execute(tool, tool_input)
           -> await tool(**tool_input)
              -> BaseTool.__call__        app/tool/base.py
                 -> validate_arguments
                    -> JSON Schema
                    -> validate_tool_arguments  [if applicable]
                 -> concrete_tool.execute
           <- original result / ToolFailure
     -> _handle_special_tool(name, result)
     -> format observation
  -> Message.tool_message(content=result, tool_call_id=...)
  -> memory.add_message(...)
```

图中省略了提前返回。例如 [Agent 遇到未知工具名或非法 JSON](../../app/agent/toolcall.py#L175) 可以直接生成错误文本，没有进入集合。这一点会影响我们能承诺的错误观测范围。

### 2.2 搜索命令是怎么推导出来的

在仓库根目录执行以下只读搜索。先用特征明确的调用参数定位主路径，再沿方法定义、同类入口和结果消费者扩展。

```bash
rg -n 'tool_input=|available_tools:|available_tools\.execute\(' app
rg -n 'class ToolCollection|def execute_all|await tool\(' app/tool
rg -n 'def __call__|def validate_arguments|class PlanningTool' app/tool
rg -n 'await (self\.planning_tool|tool)\.execute\(' app
rg -n '_handle_special_tool|_should_finish_execution|AgentState\.FINISHED' app/agent
```

1. **找到调用点。** 全仓库有许多 `execute`。`tool_input=` 能快速定位[实际传参位置](../../app/agent/toolcall.py#L190)。这个名字只说明调用者传了什么，无法唯一确定接收对象的类。
2. **确认接收对象。** 回到[字段声明和默认构造](../../app/agent/toolcall.py#L28)，看到 `available_tools: ToolCollection = ToolCollection(...)`。再进入[集合构造函数](../../app/tool/tool_collection.py#L15)，确认 `tool_map` 中保存的是工具实例。这是默认实现的证据。子类和测试仍然可以替换实例，本题的 Agent 测试就使用了替身。
3. **看调用表达式。** `await tool(**args)` 调用对象本身，当前工具通过继承获得 [`BaseTool.__call__`](../../app/tool/base.py#L172)。`await tool.execute(**args)` 直接调用具体对象的 `execute` 方法。`await` 负责等待结果，入口由后面的表达式决定。
4. **横向检查其他入口。** 改造前 `execute_all` 自己循环调用 `await tool()`。它和集合的 `execute` 是两个并列方法。若只改后者，批量调用就没有新校验。
5. **沿返回路径读回去。** 从 `result = await ...` 的下一行开始，查谁读取结果、谁改变状态、谁把结果转成文本。正是这一步发现了 `terminate` 回归风险。

### 2.3 校验到底放在哪一层

| 调用形式 | 当前经过的逻辑 | 失败怎样交付 |
| --- | --- | --- |
| [`collection.execute(name=..., tool_input=...)`](../../app/tool/tool_collection.py#L61) | 查工具、检查外层字典，再进入 `_execute` 和 `__call__` | 集合负责构造结构化错误 |
| [`collection.execute_all()`](../../app/tool/tool_collection.py#L81) | 按注册顺序为每个工具传 `{}`，复用 `_execute` | 单项普通失败保留在原位置，后续工具继续。取消向上传播 |
| `await tool(**args)` | 经过 `__call__` 校验，没有集合的异常转换 | 参数校验异常由直接调用方接收 |
| `await tool.execute(**args)` | 直接进入具体工具的方法 | 只具备该实现及其调用方原有的错误处理 |

[`PlanningTool(BaseTool)`](../../app/tool/planning.py#L14) 确实继承了 `__call__`。但 [PlanningFlow](../../app/flow/planning.py#L195) 显式调用 `self.planning_tool.execute(...)`，[MCPServer](../../app/mcp/server.py#L44) 也直接调用 `tool.execute(...)`。继承提供方法，调用者决定使用哪一个。再看 [PlanningFlow 外层捕获](../../app/flow/planning.py#L132)，异常还可以在更上层被处理，无法仅凭一个绕过点断定主进程必然崩溃。

**本轮取舍**　通用校验归 `BaseTool`，集合负责参数展开前的检查与异常转换，两个集合入口复用同一个 `_execute`。保留已有直调语义。如果未来要求所有工具调用都强制受控，应先查清直调方依赖的返回类型和异常语义，再迁移调用点并补兼容测试。

<a id="validation"></a>

## 3. 执行前校验怎么设计，为什么第一版会漏掉字段

### 3.1 选择一份可执行的参数定义

现有工具已经通过 `parameters` 向模型描述合法输入。另写 Pydantic 参数模型可以得到明确的 Python 字段和自定义验证器，适合由模型统一生成对外 Schema 的项目。这里同时存在静态工具、[从 MCP 读入的 `inputSchema`](../../app/tool/mcp.py#L144) 和[运行时生成的字典定义](../../app/tool/create_chat_completion.py#L98)。再维护一组独立模型，就要额外解决动态 Schema、类型转换、两份定义不一致等问题。

本轮选择用 `jsonschema` 直接检查已有 `parameters`。Pydantic 继续负责构造工具对象和结果对象。工具实例创建时检查了 `parameters` 是字典，也还没有检查未来某次调用传来的 `x`。这两个检查的对象和时机不同。

按 [`validate_arguments`](../../app/tool/base.py#L122) 及其调用方的执行顺序读。

| 实际输入或定义 | 处理方式 | 选择依据 |
| --- | --- | --- |
| `tool_input=None` 或字符串 | 集合先返回 `INVALID_ARGUMENT_TYPE` | `**tool_input` 在调用前就要展开为关键字参数，可能到不了函数体 |
| `parameters=None` 或 `{}` | 只接受空字典 `{}`，传入任何字段都拒绝 | 这是项目为无参工具选择的策略。通过集合调用单个工具时仍须显式传 `tool_input={}` |
| 普通对象 Schema | 复制顶层字典，执行 `schema.setdefault("additionalProperties", False)` | 默认拒绝未知顶层键，保留工具显式声明的规则 |
| 声明动态字典 `payload` | 允许 `{"payload":{"k":"v"}}`，拒绝额外顶层字段，也拒绝示例中要求字符串却传数字的值 | 动态字段仍受该层 Schema 约束，见[三条测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L706) |
| 通用校验通过，命令还有额外条件 | 非空 Schema 路径继续调用 `validate_tool_arguments` | 把命令与字段之间的关系留给具体工具表达 |

`dict(self.parameters)` 是浅拷贝。本题只给副本的顶层设置默认值，不会把临时规则写回对外定义。它也**没有递归封闭所有子对象**。若子对象没有声明未知键策略，不能承诺每一层都严格拒绝。空 Schema 分支直接返回，也不会运行后面的工具专属检查。

### 3.2 实战案例一，为什么“未创建文件”不够

回到开头的 `create`。先看[编辑器 Schema](../../app/tool/str_replace_editor.py#L65)。`file_text` 的描述写明创建时需要，但全局 `required` 只有 `command` 和 `path`。自然语言描述不会自动变成校验器的条件规则。若把 `file_text` 直接加进全局 `required`，合法的 `view` 也会失败。

第一版通过的用例检查了 `TOOL_REJECTED` 和文件不存在。对照[实际执行顺序](../../app/tool/str_replace_editor.py#L143)，可以写出两条最终都没有文件的路径。

```text
Before
  schema passes -> execute -> _get_operator -> validate_path
  -> operator.exists -> file_text is None -> ToolError
  -> TOOL_REJECTED                    execute entered once

After
  schema passes -> validate_tool_arguments
  -> ToolValidationError -> MISSING_REQUIRED_ARGUMENT
                                      execute never entered
```

旧断言接受了第一条路径。它证明没有落盘，却容许程序先查询文件系统。如果目标已经存在，调用者还可能先收到“文件已存在”，掩盖请求缺字段这个更早就能确定的错误。

现在 [`StrReplaceEditor.validate_tool_arguments`](../../app/tool/str_replace_editor.py#L122) 在执行前按命令检查。

| 命令 | 除 `command`、`path` 外的必填项 | 容易误判的边界 |
| --- | --- | --- |
| `create` | `file_text` | 空字符串可用于创建空文件 |
| `str_replace` | `old_str` | `new_str` 可以省略 |
| `insert` | `insert_line` 和 `new_str` | `0` 与缺失不同 |
| `view`、`undo_edit` | 无新增条件必填项 | 文件存在、类型、历史记录仍由具体逻辑判断 |

检查时用 `is None`，避免把 `0` 和 `""` 当成缺参。显式传 JSON `null` 则可能先在类型校验阶段失败。这里也可以用 JSON Schema 的 `if/then`。本次用独立方法，便于复用现有命令语义并给出针对字段的提示。代价是只看对外 Schema 看不全所有条件，需要测试防止两处规则分歧。

**测试怎样变强。** [真实编辑器用例](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L735) 临时包装了类上的 `execute`，进入时先记录调用，再执行原方法。这就是本题使用的 spy。你明确批准把原预期从 `TOOL_REJECTED` 改为 `MISSING_REQUIRED_ARGUMENT`，同时保留文件断言并新增过程断言。

```python
assert result.error_code == "MISSING_REQUIRED_ARGUMENT"
assert calls == []
assert not target.exists()
```

三条断言依次证明**拒绝原因、拒绝时机、最终状态**。修正已确认的断言时，应能解释原预期与需求的冲突，以及新断言多排除了哪种错误实现。

### 3.3 引入严格校验后，为什么还要检查现有工具

[DataVisualization](../../app/tool/chart_visualization/data_visualization.py#L26) 原来要求 `code`，但属性和 [`execute`](../../app/tool/chart_visualization/data_visualization.py#L196) 使用 `json_path`。传 `json_path` 会缺 `code`，补上 `code` 又会多一个未声明字段。因此修正了 [`required`](../../app/tool/chart_visualization/data_visualization.py#L49)。这是根据定义推导出的兼容性修正，未在本轮运行真实图表生成。

再核对 [SandboxShellTool 的定义](../../app/tool/sandbox/sb_shell_tool.py#L75) 和 [Python 签名](../../app/tool/sandbox/sb_shell_tool.py#L357)。Schema 全局只要求 `action`，签名还要求 `command`。`dependencies` 里的 `list_commands` 等名字是 `action` 的值，不能靠这些键实现按 `action` 的值决定必填项。静态推演 `{"action":"list_commands"}` 可能在绑定参数时失败。该工具仍需按命令核实业务约束，本轮没有修复或集成验证。

<a id="failure"></a>

## 4. 统一错误观测后，为什么 Agent 反而可能提前结束

### 4.1 先回答 Python 的控制流问题

看 [`ToolCallAgent.execute_tool`](../../app/agent/toolcall.py#L184) 中相邻的两句。下面是保留关键控制流的简写。

```python
try:
    result = await self.available_tools.execute(name=name, tool_input=args)
    await self._handle_special_tool(name=name, result=result)
except Exception as exc:
    return f"Error: {exc}"
```

- 第一行若抛出一个未被集合处理的 `TypeError`，赋值不会完成，程序直接寻找匹配的 `except`。第二行不会执行。
- 第一行若返回一个 `ToolFailure`，赋值就完成了，Python 会继续执行第二行。对象的名称和内容不能自动改变控制流。即使对象在布尔判断中为假，这里也没有 `if result` 来跳过第二行。

当 AI 把 `raise` 改成 `return` 时，即使错误消息完全相同，也要逐行比较两条路径最后改变了哪些状态。

### 4.2 实战案例二，非法 terminate 如何改变主循环

[Terminate](../../app/tool/terminate.py#L11) 要求 `status` 为 `"success"` 或 `"failure"`。用 `terminate({})` 表示缺参调用。下表前两行是根据旧代码和拟议修改进行的控制流推演，第三行是当前实现。

| 版本 | 参数缺失后发生什么 | Agent 的结果 |
| --- | --- | --- |
| 原实现 | Python 绑定 `execute(status)` 时抛 `TypeError`，旧集合只捕获 `ToolError`，Agent 外层捕获异常 | 跳过特殊工具处理，未因此置为 `FINISHED` |
| 只把失败统一改成返回值 | 集合返回 `ToolFailure`，第二行照常执行，名称命中特殊工具，默认 `_should_finish_execution` 返回真 | 非法调用也可能结束 Agent |
| 当前实现 | [特殊工具处理](../../app/agent/toolcall.py#L219) 识别到 `ToolFailure` 立即返回 | 保留 `RUNNING`，调用方仍可看到错误 |

最后向上看 [`BaseAgent.run` 的循环条件](../../app/agent/base.py#L137)。一旦状态被置为 `FINISHED`，下一轮就不会开始。参数错误本可留给模型修正，提前结束会失去这个机会。

| 情况 | 这次工具调用成功吗 | 预期状态 |
| --- | --- | --- |
| 缺少 `status`，得到 `ToolFailure` | 否 | `RUNNING` |
| 合法报告任务完成，`status="success"` | 是 | `FINISHED` |
| 合法报告任务无法完成，`status="failure"` | 是 | `FINISHED` |

第三行特别容易混淆。`status="failure"` 是调用者请求报告的**业务结局**，`ToolFailure.status="error"` 描述的是**这次工具调用失败**。按返回字符串中有没有 `failure` 决定结束状态，会混淆这两种含义。

**如何组合测试证据。** [工具层测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L859) 用真实 `Terminate` 验证合法参数和缺参返回类型。[Agent 状态测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_agent_special_tool_regression.py#L140) 运行真实 `execute_tool` 与状态处理方法，通过 [`_FakeCollection`](../../tests/practice/task_02_tool_contract_and_side_effects/test_agent_special_tool_regression.py#L101) 注入预设结果。失败用例甚至传入了合法的 `"success"`，特意让集合返回失败对象，以隔离 Agent 对失败结果的反应。两组测试分别验证生产者和消费者，尚未用真实集合跑完整个 Agent 回合。

### 4.3 为什么扩展 ToolFailure，保留 ToolResult

[`ToolResult`](../../app/tool/base.py#L43) 是公共结果模型。它的 `__bool__` 遍历字段，只要其中任一字段有真值，整个对象就为真。设想在父类加入一个默认值为 `"ok"` 的字段。

```text
Current empty ToolResult     -> all original fields empty -> False
Hypothetical status = "ok"   -> at least one true field   -> True
```

空结果会从[无输出分支](../../app/agent/toolcall.py#L200) 进入字符串格式化分支。默认值全为 `None` 时没有这个真值变化，但仍会扩大公共字段集合。当前设计把新增信息集中在 [`ToolFailure(ToolResult)`](../../app/tool/base.py#L237)，保留成功返回和 [Task 01 的兼容约定](../../tests/practice/task_01_file_path_sandbox/test_task01_file_path_sandbox.py#L344)。

开头缺 `file_text` 的例子，按当前逻辑得到的关键字段如下，省略继承字段。

```json
{
  "status": "error",
  "error_code": "MISSING_REQUIRED_ARGUMENT",
  "retryable": false,
  "hint": "Provide file_text when using command 'create'."
}
```

程序用 `error_code` 和 `retryable` 做确定性判断，模型可根据提示补参。`status` 用 `Literal["error"]` 约束。为兼容旧式 `ToolFailure(error="...")`，构造器仍允许 `error_code=None`、空 `hint`。本轮完整字段保证来自集合的具体错误构造分支，无法仅凭类名推断所有旧实例都满足要求。

### 4.4 逐个检查异常分支

[`ToolValidationError`](../../app/exceptions.py#L8) 继承 `ToolError`。[`ToolCollection._execute`](../../app/tool/tool_collection.py#L25) 先捕获更具体的子类，否则缺参会被归到业务拒绝，专用错误码就丢了。

| 来源 | 当前错误码或动作 | `retryable` |
| --- | --- | --- |
| 工具名未注册，直接调用集合 | `TOOL_NOT_FOUND` | `False` |
| 必填字段缺失，包括编辑器条件必填 | `MISSING_REQUIRED_ARGUMENT` | `False` |
| 默认规则下的未知顶层字段 | `UNEXPECTED_ARGUMENT` | `False` |
| 非字典输入、类型错误、其余未细分的 Schema 值约束 | `INVALID_ARGUMENT_TYPE` | `False` |
| 工具抛 `ToolError` | `TOOL_REJECTED` | `False` |
| 抛出匹配该分支的 `TimeoutError` | `TIMEOUT` | 仅本次分类为 `read_only` 时为 `True` |
| 其他普通异常 | `TOOL_INTERNAL_ERROR` | `False` |
| `asyncio.CancelledError` | 向上抛出 | 无错误对象 |

这里有三个值得保留的 Review 习惯。

- **检查空消息。** `str(TimeoutError())` 和 `str(RuntimeError())` 可以是空字符串。旧逻辑依赖异常文本，导致对象有 `hint`，字符串却可能为空。现在集合为超时补工具名，为未知故障补异常类型。[`ToolFailure.__str__`](../../app/tool/base.py#L252) 再从错误、输出、错误码或默认文本中选择消息，保留 `Error:` 和提示。[回归测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L794) 检查了字段、非空错误和前缀。提示拼接可由源码确认，这两条测试未直接断言 `result.hint in str(result)`。
- **检查错误在哪一层被消费。** [`execute_tool`](../../app/agent/toolcall.py#L200) 使用 `str(result)`，[`act`](../../app/agent/toolcall.py#L147) 还可能截断文本后写回消息。不能宣称模型收到了完整的四字段 JSON。后续调度器应在字符串化前消费结构化对象。
- **检查工具内部有没有捕获异常。** [`MCPClientTool.execute`](../../app/tool/mcp.py#L45) 可以自行返回 `ToolResult(error=...)`。集合的 `except` 只处理抛出的异常，这类旧结果不会自动变成 `ToolFailure`。

<a id="effects"></a>

## 5. 副作用、重试与取消分别解决什么问题

### 5.1 同一个工具可以有不同的副作用

这里关注的是一次调用对业务可见状态的影响。只读操作查询状态。幂等写在约定条件下重复同一意图，业务效果与执行一次相同。非幂等写重复一次可能产生额外效果。缺少证据时按最后一类处理。默认值是一项保守策略，不能据此断定某个未知工具一定会写数据。

| 分类 | 设计示例 | 本轮遇到 `TimeoutError` |
| --- | --- | --- |
| `read_only` | 查看文件，不改变文件内容 | `retryable=True` |
| `idempotent_write` | 假设服务承诺在有效期内同一操作键只生效一次，重复提交同一写请求 | `retryable=False` |
| `non_idempotent_write` | 同一位置重复插入文本，或缺少明确声明 | `retryable=False` |

**你在本题选择了静态默认值加调用级动态分类。** 如果只给编辑器一个静态标签，全部标读会错误放行写操作，全部标写会让 `view` 失去只读策略。拆成多个工具又会改变现有接口。因此 [基类](../../app/tool/base.py#L164) 返回静态 `side_effect`，[编辑器](../../app/tool/str_replace_editor.py#L116) 只把 `view` 判为只读，其他命令和不确定输入都保守分类。

为什么不把本次结果写回 `self.side_effect`？集合保存的是同一个工具实例。设想 A、B 两次调用将来可以交错执行。

```text
A: view    -> self.side_effect = read_only
A: await ...
B: create  -> self.side_effect = non_idempotent_write
A: resume  -> reads B's value
```

这是错误设计的推演。即使没有并发，遗漏某个分支的赋值也可能保留上次结果。当前实现直接返回本次判断，不操作文件、不写实例字段，也[不把内部属性加入模型参数](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L694)。

[连续三次分类的测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L649) 验证 `view → create → view`、静态默认值和历史记录。[无 I/O 检查](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L664) 监控选定文件接口与 `_get_operator`。它们能发现这些接口的误用，未覆盖任意 I/O 或真实并发调度。

### 5.2 “允许重放”和“允许纠正”是不同的决定

- 缺少 `file_text` 时，原样重放仍然缺字段。`retryable=False` 合理。模型补全字段后构造了另一条调用，属于自纠。
- 只读查询超时，重复读取可能看到更新后的数据，仍然没有重复写的问题。本题只给出重试资格。是否有时间、配额和剩余次数由后续调度器判断。
- 写超时可能发生在执行前，也可能发生在写已完成、响应还没返回时。后一种情况下再次执行可能产生额外效果。即使写入固定值本身幂等，如果期间其他用户已修改同一资源，重放旧值也可能覆盖新值。

**当前实现的时机很具体。** [超时分支](../../app/tool/tool_collection.py#L44) 在捕获 `TimeoutError` 后才调用 `get_side_effect(tool_input)`。当前没有在每次成功调用前执行分类和调度，也没有将所有网络异常都判为可重试。[动态分类联动测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L603) 用同一个工具的读写模式验证超时判断。后续若做并发和审批，分类需要提前到校验通过后、真正执行前。

### 5.3 取消为什么不能转换成 ToolFailure

请求参数有误时，模型可以改参后继续工作。上层主动取消异步任务时，则期望正在等待的调用退出，让上层决定清理或替换任务。若返回普通失败，批量循环还可能继续调用下一项。

当前 Python 环境下 `asyncio.CancelledError` 直接继承 `BaseException`，`except Exception` 不会捕获它。本题讨论的是异步任务取消，不能用捕获所有异常再返回失败对象的方式处理。

[两条取消测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L552) 的执行顺序值得保留。

```text
test task                          tool task
  create_task(...)              -> enter execute()
  await started.wait()          <- started.set()
  task.cancel()                 -> suspended at await
  await task                    <- CancelledError
  pytest.raises verifies signal
```

先用 [`asyncio.Event`](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L106) 确认被测逻辑已经启动，再请求取消。若创建任务后立刻取消，尚未运行的任务也可能成功取消，测试就没有经过集合的异常处理。固定等待几毫秒也无法保证任务已经进入目标位置。

这只证明**取消信号可从被测协程传回等待者**。子进程是否仍在执行、远端写操作是否生效、旧结果能否写回当前会话，都需要分别验证。完整推导见[课前笔记第五节](NOTES.md#L250)。

<a id="evidence"></a>

## 6. 从 Red 到回归，测试到底证明了什么

### 6.1 实际运行记录

Red 表示先用测试暴露缺陷，Green 表示实现满足了该批测试。每次增加用例后，分母和验证范围都会变化。以下按 Pi 的实际运行顺序列出关键结果。

| 阶段 | 运行范围 | pytest 摘要 | 当时能得出的结论 |
| --- | --- | --- | --- |
| 第一版 Red | Task 02 | `26 failed, 8 passed, 5 warnings` | 建立 34 项初始基线。同阶段 Task 01 为 `28 passed` |
| 加强后的 Red | Task 02 | `41 failed, 11 passed, 6 warnings` | 加入宽松签名、Agent 状态、取消等检查。失败中含测试自身问题 |
| 首次实现 | Task 02 | `2 failed, 50 passed, 6 warnings` | 一处异步标记未生效，一处 `TOOL_REJECTED` 提示为空，分别修测试和实现 |
| 修正后 | Task 02、Task 01 分别运行后再合跑 | `52 passed`、`28 passed`，合计 `80 passed, 7 warnings` | 两组已有断言通过 |
| 补三工具用例 | Task 01 + 02 | `82 passed, 7 warnings` | 两条用例加在上一轮 Green 后，没有对应的实现前 Red 记录 |
| 定向 Review 后先补测试 | Task 02 | `9 failed, 57 passed, 14 warnings` | 共 66 项，复现条件必填、空异常消息、空 Schema 和类型约束问题 |
| 修复并重建容器后 | Task 02 | `66 passed, 14 warnings in 0.37s` | 本题用例全部通过，含 Agent 状态与替身隔离共 4 项 |
| 最终合跑 | `tests/practice/` | `94 passed, 14 warnings in 0.45s` | Task 01 的 28 项和 Task 02 的 66 项合计 94 项 |
| 调整顺序复跑 | Agent 测试 → 工具契约测试 → Task 01 | `94 passed, 14 warnings in 0.41s` | 这个顺序下没有观察到替身污染导致的失败，仍是同一批 94 项 |

最后一轮 9 个失败可按具体用例核算。不要把 9 个失败用例说成 9 个独立产品缺陷。

| 失败组 | 数量 | 修复落点 |
| --- | ---: | --- |
| `create`、`str_replace`、`insert` 缺少条件必填字段 | 3 | 增加工具专属执行前检查 |
| `TimeoutError()`、`RuntimeError()` 消息为空 | 2 | 构造有效错误文本，字符串格式化兜底 |
| `parameters=None` 和 `parameters={}` 接受任意入参 | 2 | 无参数声明只允许空输入 |
| 固定 `status` 与复用 `SideEffectType` | 2 | 约束模型字段及分类方法返回注解 |

最后两项中，[`get_type_hints`](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L853) 检查的是类型声明。Python 返回类型注解本身不会阻止自定义方法返回非法字符串。字段的运行时构造校验另由 [`PlainTool` 的合法值和非法值测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L591) 覆盖。

### 6.2 两个容易被假通过掩盖的问题

**问题一，计数为 0 就一定走过校验器吗？**

[第一种测试工具](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L31) 的签名是 `execute(self, x: str)`。假设删掉框架校验，传入 `{}` 或 `{"x":"1","y":"2"}`，Python 在进入方法体之前就可能抛 `TypeError`。如果外层又捕获这个错误并返回 `ToolFailure`，测试看到的仍是“失败对象 + 计数 0”。而仅传错类型时，普通 Python 类型注解本身不会做这样的检查。

[第二种测试工具](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L174) 保留 `x` 必填且必须为字符串的 Schema，执行函数改用 `**kwargs` 收集任意关键字。这样一旦校验失效，三种非法字典都能进入函数体并增加计数。把[执行次数测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L365) 和[错误码断言](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L425) 结合，才能排除“碰巧由函数签名拒绝”的解释。

**问题二，一个失败的工具能证明故障隔离吗？**

单个工具只能证明错误被转换。要验证失败后其他工具继续执行，就要在失败项后面再放一个工具。要验证顺序，还必须让前后两个正常结果可区分。

| [三工具用例](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L517) | 结果顺序 | 每项底层执行次数 |
| --- | --- | --- |
| 中间工具抛运行时异常 | `"ok"`、`ToolFailure`、`"third-ok"` | `1, 1, 1` |
| 中间工具缺必填字段 | `"ok"`、`MISSING_REQUIRED_ARGUMENT` 对应的失败对象、`"third-ok"` | `1, 0, 1` |

两个用例只改变中间失败的阶段。单看结果列表，它们都失败了一项。看调用次数才能区分“执行后失败”和“执行前被拒绝”。当前 `execute_all` 是顺序执行，这里没有验证并发隔离。

**以后 Review 测试的办法**　先想象删掉正在验证的实现，再问现有断言是否仍可能通过。如果可能，找出另一种也能产生同样结果的机制，调整测试输入、替身或观测点，让两种实现产生不同结果。

### 6.3 测试本身也会引入故障

| 本轮遇到的问题 | 怎么定位 | 下次怎样处理 |
| --- | --- | --- |
| 测试收集失败，根本没到断言 | 先看 Pydantic 的类定义报错，检查子类覆盖字段有没有类型注解 | 给继承字段明确注解，内部计数用 `PrivateAttr`，不把测试状态混进公开模型 |
| 测试未按异步用例执行 | 看失败函数上方的 `@pytest.mark.asyncio` 是否真的在代码行中 | 这次一处标记被并进注释。先修测试声明，再确认业务断言仍然成立 |
| 为证明没有 I/O 而干扰 pytest 自身 | 检查是否全局修改 `Path.exists` 等框架也调用的方法 | 缩小监控面，选 `_get_operator` 和具体读写接口，测试结束恢复 |
| 为导入 Agent 在模块顶层替换 SDK | 看其他模块是否会读到同一个 `sys.modules` 缓存 | [用上下文管理器限定替身生命周期](../../tests/practice/task_02_tool_contract_and_side_effects/test_agent_special_tool_regression.py#L75)，退出时恢复缓存并验证结果 |
| 单看 `git diff --stat` 遗漏测试和容器文件 | 同时看 `git status --short --untracked-files=all` | 将未跟踪测试和开发镜像配置一并 Review。工作区还有 Task 01 改动，不能把全部 diff 都计入本题 |

### 6.4 环境与结果怎样复核

版本约束在 [requirements.txt](../../requirements.txt#L44)、[setup.py](../../setup.py#L37) 和 [Dockerfile.dev](../../Dockerfile.dev#L21)。最后一轮三处统一为 `jsonschema~=4.23.0`。原容器中实际安装的是 `4.26.0`，重建后 Pi 输出和本次只读复核均为 `4.23.0`，挂载的 `/workspace` 对应 `loggerhead`。

以下是从仓库根目录复核所需的命令。前两条检查环境，后三条可重现本题、全体练习和指定顺序的回归。

```bash
docker inspect --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{end}}' openmanus-dev
docker exec openmanus-dev python -c 'from importlib.metadata import version; print(version("jsonschema"))'
t02=tests/practice/task_02_tool_contract_and_side_effects
docker exec openmanus-dev pytest -q "$t02/"
docker exec openmanus-dev pytest -q tests/practice/
docker exec openmanus-dev pytest -q \
  "$t02/test_agent_special_tool_regression.py" \
  "$t02/test_tool_contract.py" \
  tests/practice/task_01_file_path_sandbox/
```

读取报告要核对路径、数量和失败摘要。若命令经 `| tail` 截取末尾，最后一条命令成功不能单独证明 pytest 成功。本轮依据实际 pytest 摘要记录。截取的警告中可以看到 Pydantic 类式配置和 `__fields__` 的弃用提示，未对 14 条警告逐条归因。

### 6.5 仍然值得跟踪的边界

- **条件字段的独立覆盖。** [`insert` 用例](../../tests/practice/task_02_tool_contract_and_side_effects/test_tool_contract.py#L760) 同时省略两个字段，只明确检查 `insert_line` 出现在提示中。若以后误删 `new_str` 检查，该用例仍可能通过。可再分别测试“保留 `insert_line=0`，只缺 `new_str`”和“只缺 `insert_line`”。
- **替身隔离范围。** [恢复测试](../../tests/practice/task_02_tool_contract_and_side_effects/test_agent_special_tool_regression.py#L169) 断言退出后 `app.agent.toolcall` 不存在。如果其他测试已提前导入它，正确恢复应保留原模块。更通用的验证是比较进入前后的模块对象身份。这是源码审查发现的测试前提，当前混跑未复现失败。
- **错误表示与外部集成。** 直调 `execute`、工具自行返回 `ToolResult(error=...)` 和真实远端 MCP 行为仍有覆盖边界。未运行真实 LLM 对话或整个仓库的测试套件。通用异常分支还可能把原始异常文本展示给模型，生产接入前应单独审查脱敏、长度和诊断日志。

<a id="prompt"></a>

## 7. 面试中如何把需求转成给 Pi 的指令

### 7.1 复盘这次协作

初始探索找到了主路径，但对 `__call__` 的覆盖范围估计过大。随后你要求 Pi 补查直调、批量入口和上层异常处理，并明确保留直调语义。进入测试阶段后，你又把宽松签名、真实 Agent 状态和三工具保序写进要求。最后在 82 项通过后，仍然根据执行顺序找到条件必填和空字符串问题。

这几轮里，指令逐渐从“覆盖错误场景”变成“给出哪条调用路径、执行了几次、最终状态是什么”。下次可以直接从题面里的动词推导这些要求。

| 从题面或源码读到的线索 | 需要开发者决定的事 | 可以交给 Pi 的工作 |
| --- | --- | --- |
| 不得调用底层工具 | 把执行次数纳入验收，排除签名绑定干扰 | 设计 `**kwargs` 测试工具、计数器和真实类的 spy |
| 统一结构化错误 | 统一到哪一层，哪些入口保留旧语义 | 查找结果消费者，列异常映射，补 Agent 状态测试 |
| 不得吞掉取消 | 取消必须原样到达等待者 | 用 `Event` 同步启动，覆盖单个和批量入口 |
| 默认保守，且编辑器同时支持读写 | 决定动态分类、超时策略和禁止自动重放的范围 | 实现分类方法，测三种声明、默认值和跨调用状态 |
| 已确认断言与真实需求冲突 | 先判断断言是否错误，批准具体修改和新增证据 | 给出修改前后的失败原因与测试差异，保留其他有效断言 |

### 7.2 下次可以采用的四轮节奏

以下是为 4.5 小时面试中的单题设计的 **40–60 分钟练习建议**，不代表此次实际耗时。四轮指令根据本题重新整理，便于迁移到下一题。

**第一轮，读代码并确定边界，约 8 分钟。** 入口和结果消费者决定改动范围。先要求证据。

> 只读 TASK.md、相关源码和已有测试。用 ASCII 画从模型参数到结果写回的调用链，列出能进入底层执行的入口，分别标明校验、异常捕获、结果消费和状态改变的位置。给出文件与方法，列出兼容风险和需要我决策的事项，暂不改代码。

**第二轮，建立能区分错误实现的 Red，约 12 分钟。** 此时应已决定验收入口、错误策略和兼容范围。

> 只新增测试。覆盖非法参数执行 0 次、合法和运行时失败各 1 次，排除 Python 签名碰巧拒绝的干扰。用真实编辑器验证条件缺参，用三个工具验证批量顺序和继续执行，用真实 Agent 状态处理验证特殊工具成功与失败。在容器内先跑基线，分开报告功能缺失、测试错误和环境问题。

**第三轮，实现并回归，约 20 分钟。** 只指定影响行为的约束，内部函数组织留给 Pi。

> 按已确认的方案实施统一校验、错误转换和调用级副作用分类。保留成功返回、直接 execute 和取消语义。修复有证据的兼容问题，说明超出题面所列模块的每一处原因。不提前做调度或自动重试，不得静默修改已确认断言。运行本题及受影响的上一题测试，列出差异、未跟踪文件和未覆盖项。

**第四轮，定向 Review 和修复，约 10 分钟。** 对每个影响验收的问题，给出最小反例和能区分修复前后的断言。本次编辑器问题可以这样表达。

> create 缺 file_text 时，原测试只证明没有落盘。请先加 spy 证明 execute 调用为 0 次，保留未落盘断言。我确认原错误码应由 TOOL_REJECTED 改为 MISSING_REQUIRED_ARGUMENT。先给修复前失败证据，再做针对性修复和完整回归。

**收尾判断**　发现执行时机错误、错误状态导致提前终止、取消被吞或写请求可被误重放，优先修复。已确认范围以外的直调迁移、全仓工具治理和调度器重构，记录风险与后续验证方法，避免占用后续题目的时间。

<a id="practice"></a>

## 8. 教材、真实项目和工程权衡

### 8.1 把课前理论落到这次代码上

教材主题沿用[课前笔记的四书映射](NOTES.md#L94)。每个主题只保留一个能解释本次决策的问题。

| 理论主题 | 本题中的具体判断 | 能据此做出的工程选择 |
| --- | --- | --- |
| 《深入理解 AI Agent》工具接口与动作反馈 | 向模型发送工具定义，无法证明返回的实参一定符合要求 | 在实际执行前校验，把缺什么字段反馈给模型，允许下一轮修正 |
| 《DDIA》模式演化与部分失效 | 兼容未知字段可能改变动作含义。写超时也无法证明动作未发生 | 顶层默认封闭，明确声明动态扩展区。未知写结果先核实再决定 |
| 《深入理解 AI Infra》推理负载与前缀复用 | 工具定义进模型输入，每次调用的风险分类只供运行时使用 | 保持对外定义稳定，把短提示放入本次观测。本题没有测缓存命中率或推理成本 |
| 《System Design Interview》重试预算与过载控制 | 多层自动尝试会重复消耗同一请求预算 | 本题提供重试资格，后续统一管理总时限与尝试次数 |

**为什么严格拒绝未知字段？** 沿用[课前设计例](NOTES.md#L127)，假设某工具只接受 `order_id`。模型额外传入 `dry_run=true`，意图仅做预览。静默丢掉该字段后，保留下来的参数可能足以执行真实操作。拒绝该请求可以让调用方看见能力不匹配。若业务确实需要自由扩展，应该在 Schema 中明确开放相应字段并限制值类型。本题的动态字典测试正好覆盖后一种需求。

**为什么把重试集中到一个位置？** 假设网关、SDK 和工具代码各自允许最多 3 次尝试，每层都完整触发下层尝试，最坏可产生 `3 × 3 × 3 = 27` 次底层请求。若严格串行且每次正好耗时 5 秒，仅请求时间就达 135 秒，还未计入退避。这是[预算推演](NOTES.md#L222)，没有测得本项目发生过这样的请求放大。

**生产系统还需要什么？** [课前笔记中的业务幂等案例](NOTES.md#L660) 说明，写入恢复还要核实操作键的作用域、参数是否相同、服务端保存结果的周期，以及能否查询已有结果。仅有一个本地 `idempotent_write` 标签，无法证明远端承诺了这些行为。若两个不同意图都能更新同一资源，还需要版本条件或按资源串行，防止旧请求覆盖新值。

### 8.2 如何联系自己的简历，哪些话可以说

以下“已有经历”来自个人 `简历项目经历.md`，可对照[课前项目映射](NOTES.md#L716)。右栏是由本次练习推导的设计或验证方法，不能直接说成线上已部署的实现。

| 项目 | 已有经历 | 从 Task 02 能进一步讨论的设计 |
| --- | --- | --- |
| 千岛智能客服 | 开发 Tool-Use Runtime，编排模型调用、工具执行和结果回填。实现轮次限制、重复工具检测、协作式中断与 Callback 回复机制 | 将参数错误与瞬时故障分开计数。即使 `retryable=False`，模型也可能下一轮再发同样请求，需要结合历史调用和轮次限制判断有无进展 |
| 千岛卖家助手 | 封装卖家配置、商品和订单查询工具，区分数据查询与敏感操作。借助 Langfuse Trace/Span 定位身份混淆和价格编造 | 订单号类型正确仍可能不属于当前用户。应从可信会话取得身份，再校验资源归属。用轨迹区分查错对象、工具调用失败和模型忽略返回值 |
| BubbleSkills | 参与技能元数据、目录、能力和安全约束校验，并以语义评审和真实任务消融评估质量 | 发布时检查定义自洽，例如 `required`、`properties` 与签名冲突。运行时再用非法输入和执行次数验证真实行为 |

**一段适合面试的项目回答**

> 在千岛的 Tool-Use 循环里，我做过工具执行和结果回填，也处理过重复调用和新消息中断问题。这次用 OpenManus 练习时，我把其中一个问题单独拆开，研究工具失败以后，运行时究竟知道什么。比如模型缺参数，程序应该在执行前拒绝并让模型修正。写操作超时则不同，调用方还要确认它有没有生效。我在练习里通过错误码、执行次数和 Agent 状态验证了这些区别。若把这套设计接入真实业务，还要对照每个服务的授权、查单和幂等约定。

可陈述的生产经历、OpenManus 的练习实现和拟议的改进已经分开。没有证据表明线上采用了本题完全相同的四字段模型或三级标签，也不能把简历中的效果指标归因于这次练习。

<a id="interview"></a>

## 9. 面试答辩与下一题

### 9.1 约 90 秒讲清这道题

> 我接手后先确认了两个执行入口。单工具调用和批量调用原来各自执行工具，直接调用工具的 execute 还会绕过基类的调用逻辑。我把本轮完整契约限定在两个集合入口，保留直调行为。
>
> 现有工具已经有 JSON Schema，还有动态 MCP 定义。我决定复用它们，在基类实际执行前校验，由集合把普通异常统一转成失败结果，并让异步取消继续向上传播。文件编辑器既能读又能写，所以我选择按本次命令分类，只有 view 按只读处理，分类结果不写回共享实例。
>
> 我让 Pi 先写测试，再做实现。Review 时发现两个问题。一个是创建文件缺参数时，虽然没有落盘，工具却已经查过文件系统。我要求把缺参检查提前，用 spy 证明底层调用为零。另一个是异常变成返回值以后，非法 terminate 也可能走到结束逻辑。我要求同时验证失败保留运行态，以及合法报告任务失败仍然能够结束。
>
> 最后本题 66 项通过，连同上一题共 94 项通过。这个结果覆盖约定的工具入口和隔离后的 Agent 状态逻辑，真实远端调用、自动重试和写操作恢复仍需单独验证。

### 9.2 面试官追问时用哪些证据

| 追问 | 先回答机制，再给证据 |
| --- | --- |
| 为什么模型已经看过 Schema，还要校验？ | 模型看到的是定义，运行时拿到的是具体值。展示 `create` 缺 `file_text` 仍能通过原始全局必填检查的例子 |
| 怎么证明无效参数没执行？ | 用接受任意关键字的测试工具排除签名干扰，再用真实编辑器的调用记录、错误码和文件终态交叉验证 |
| 统一返回失败对象有什么风险？ | 调用方会继续执行下一行。展示 `terminate` 的状态变化及两种合法终止结果 |
| 为什么幂等写也不自动重试？ | 本轮保守策略只允许只读超时重试。是否可重放还取决于业务键、服务端保证和并发更新 |
| 怎样判断 AI 真的完成了任务？ | 核实真实入口、失败时机、状态变化、原始测试输出和未跟踪文件，明确哪些路径仍未验证 |

### 9.3 带到后续任务的三个问题

- [任务 03 · 子进程硬超时与资源回收](../03-subprocess-timeout/TASK.md)　调用方收到超时以后，子进程与派生进程是否仍在运行？下一次请求能否正常执行？
- [任务 04 · 调度与审批](../04-tool-scheduler-and-approval/TASK.md)　怎样在执行前消费动态分类，实现读并发、写串行、审批和结果保序？本题的写超时仍返回 `TIMEOUT`，非幂等写的 `status_unknown` 是后续要求。
- [任务 13 · 崩溃恢复](../13-crash-recovery-and-pivot/TASK-part1.md)　重启后如何区分已完成步骤和结果未确认的写步骤？已完成的步骤可复用结果，未确认的非幂等写需要挂起并查证。

**下次接手陌生项目的第一步**　先选一条最小失败输入，从入口读到真正改变状态的位置，再沿返回路径读回调用者。把“执行前要拦住什么、执行中允许发生几次、执行后谁会改变状态”写成可观察的验收条件，再交给 AI 实现。
