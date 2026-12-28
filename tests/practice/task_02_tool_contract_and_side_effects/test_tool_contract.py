"""Task 02 — 工具契约强校验 / 结构化错误观测 / 副作用分级（Red 基线）。

本文件为「功能实现前」的测试基线：断言的是目标契约，当前生产代码未实现，
预期大量用例红灯（属性/方法缺失、异常未被转换、未知字段被吞等）。

约束说明：
- 仅依赖容器已安装的轻量模块（BaseTool/ToolFailure/ToolCollection/StrReplaceEditor/
  Terminate），不引入 jsonschema/openai/tiktoken/boto3/daytona/pandas。
- app.agent.toolcall（execute_tool/_handle_special_tool）无法在轻量容器导入
  （依赖 tiktoken/openai/boto3），其回归测试以 ToolCollection 契约层隔离形式设计。
- 不跳过、不 xfail、不弱断言。
"""

import asyncio
from pathlib import Path
from typing import Any, Literal, get_args, get_type_hints

import pytest
from pydantic import PrivateAttr, ValidationError

from app.exceptions import ToolError
from app.tool.base import BaseTool, SideEffectType, ToolFailure, ToolResult
from app.tool.str_replace_editor import StrReplaceEditor
from app.tool.terminate import Terminate
from app.tool.tool_collection import ToolCollection


# --------------------------------------------------------------------------
# Stub 工具（测试专用，最小 BaseTool 子类；用 PrivateAttr 计数调用次数）
# --------------------------------------------------------------------------
class CountingTool(BaseTool):
    """严格签名 execute(x: str)，记录调用次数。"""

    name: str = "counting"
    description: str = "counting stub"
    parameters: dict = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
    }
    _execute_calls: int = PrivateAttr(default=0)

    async def execute(self, x: str) -> str:
        self._execute_calls += 1
        return f"ok:{x}"


class ExplodingTool(BaseTool):
    """execute 抛 RuntimeError，记录调用次数。"""

    name: str = "exploding"
    description: str = "exploding stub"
    parameters: dict = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
    }
    _execute_calls: int = PrivateAttr(default=0)

    async def execute(self, x: str) -> str:
        self._execute_calls += 1
        raise RuntimeError("boom")


class RejectingTool(BaseTool):
    """execute 抛 ToolError（业务拒绝）。"""

    name: str = "rejecting"
    description: str = "rejecting stub"
    parameters: dict = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
    }

    async def execute(self, x: str) -> str:
        raise ToolError("business rejection")


class NoArgTool(BaseTool):
    """无必填参数的合法工具。"""

    name: str = "noarg"
    description: str = "no-arg stub"
    parameters: dict = {"type": "object", "properties": {}, "required": []}
    _execute_calls: int = PrivateAttr(default=0)

    async def execute(self, **kwargs) -> str:
        self._execute_calls += 1
        return "ok"


class NoArgExplodingTool(BaseTool):
    """无必填参数，execute 抛 RuntimeError。"""

    name: str = "noarg_exploding"
    description: str = "no-arg exploding"
    parameters: dict = {"type": "object", "properties": {}, "required": []}
    _execute_calls: int = PrivateAttr(default=0)

    async def execute(self, **kwargs) -> str:
        self._execute_calls += 1
        raise RuntimeError("boom")


class HangingTool(BaseTool):
    """execute 永久挂起，用于取消传播；_started 用于同步工具启动。"""

    name: str = "hanging"
    description: str = "hanging stub"
    parameters: dict = {"type": "object", "properties": {}, "required": []}
    _started: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)

    async def execute(self, **kwargs) -> str:
        self._started.set()
        await asyncio.Event().wait()
        return "never"


class ReadOnlyTimeoutTool(BaseTool):
    """read_only + TimeoutError。"""

    name: str = "ro_timeout"
    description: str = "read-only timeout stub"
    side_effect: str = "read_only"
    parameters: dict = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
    }

    async def execute(self, x: str) -> str:
        raise TimeoutError("timed out")


class WriteTimeoutTool(BaseTool):
    """non_idempotent_write + TimeoutError。"""

    name: str = "write_timeout"
    description: str = "write timeout stub"
    side_effect: str = "non_idempotent_write"
    parameters: dict = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
    }

    async def execute(self, x: str) -> str:
        raise TimeoutError("timed out")


class DynamicSchemaTool(BaseTool):
    """动态 schema（嵌套对象允许任意键），顶层额外键应被拒绝。"""

    name: str = "dyn"
    description: str = "dynamic schema stub"
    parameters: dict = {
        "type": "object",
        "properties": {
            "payload": {
                "type": "object",
                "additionalProperties": {"type": "string"},
            }
        },
        "required": ["payload"],
    }
    _execute_calls: int = PrivateAttr(default=0)

    async def execute(self, payload: dict, **kwargs) -> str:
        self._execute_calls += 1
        return "ok"


class KwargsCountingTool(BaseTool):
    """execute 使用 **kwargs 接收任意参数，Schema 仍声明 x 为必填字符串。

    用于排除 Python 函数签名提前抛 TypeError 的干扰，证明缺参/类型错/未知字段
    均在框架层被拒绝且 execute 调用次数为 0。
    """

    name: str = "kwargs_counting"
    description: str = "kwargs counting stub"
    parameters: dict = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
    }
    _execute_calls: int = PrivateAttr(default=0)

    async def execute(self, **kwargs) -> str:
        self._execute_calls += 1
        return "ok"


class IdempotentWriteTimeoutTool(BaseTool):
    """idempotent_write + TimeoutError。"""

    name: str = "idem_timeout"
    description: str = "idempotent write timeout stub"
    side_effect: str = "idempotent_write"
    parameters: dict = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
    }

    async def execute(self, x: str) -> str:
        raise TimeoutError("timed out")


class PlainTool(BaseTool):
    """不覆盖 side_effect 字段，依赖基类默认/校验。"""

    name: str = "plain"
    description: str = "plain stub"
    parameters: dict = {"type": "object", "properties": {}, "required": []}

    async def execute(self, **kwargs) -> str:
        return "ok"


class ThirdNoArgTool(BaseTool):
    """第三个无必填参数的合法工具（可区分返回值，用于 execute_all 顺序测试）。"""

    name: str = "third_noarg"
    description: str = "third no-arg stub"
    parameters: dict = {"type": "object", "properties": {}, "required": []}
    _execute_calls: int = PrivateAttr(default=0)

    async def execute(self, **kwargs) -> str:
        self._execute_calls += 1
        return "third-ok"


class EmptyTimeoutTool(BaseTool):
    """TimeoutError 无消息，用于验证错误观测不为空。"""

    name: str = "empty_timeout"
    description: str = "empty-message timeout stub"
    side_effect: str = "read_only"
    parameters: dict = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
    }

    async def execute(self, x: str) -> str:
        raise TimeoutError()


class EmptyRuntimeErrorTool(BaseTool):
    """RuntimeError 无消息，用于验证错误观测不为空。"""

    name: str = "empty_runtime"
    description: str = "empty-message runtime stub"
    parameters: dict = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
    }

    async def execute(self, x: str) -> str:
        raise RuntimeError()


class NoSchemaTool(BaseTool):
    """parameters=None，不应接收任意参数。"""

    name: str = "no_schema"
    description: str = "no schema stub"
    parameters: Any = None
    _execute_calls: int = PrivateAttr(default=0)

    async def execute(self, **kwargs) -> str:
        self._execute_calls += 1
        return "ok"


class EmptySchemaTool(BaseTool):
    """parameters={}，不应接收任意参数。"""

    name: str = "empty_schema"
    description: str = "empty schema stub"
    parameters: dict = {}
    _execute_calls: int = PrivateAttr(default=0)

    async def execute(self, **kwargs) -> str:
        self._execute_calls += 1
        return "ok"


class DynamicSideEffectTimeoutTool(BaseTool):
    """动态副作用分类 + TimeoutError：mode=read -> read_only，否则写。"""

    name: str = "dyn_side_timeout"
    description: str = "dynamic side-effect timeout stub"
    side_effect: str = "non_idempotent_write"
    parameters: dict = {
        "type": "object",
        "properties": {"mode": {"type": "string"}},
        "required": ["mode"],
    }

    async def execute(self, mode: str) -> str:
        raise TimeoutError("timed out")

    def get_side_effect(self, arguments):
        if arguments and arguments.get("mode") == "read":
            return "read_only"
        return "non_idempotent_write"


# --------------------------------------------------------------------------
# 一、入参严格校验（ToolCollection.execute 为验收入口）
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_missing_required_rejected_execute_zero():
    tool = CountingTool()
    coll = ToolCollection(tool)
    result = await coll.execute(name="counting", tool_input={})
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
async def test_wrong_type_rejected_execute_zero():
    tool = CountingTool()
    coll = ToolCollection(tool)
    result = await coll.execute(name="counting", tool_input={"x": 123})
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
async def test_unknown_field_rejected_execute_zero():
    tool = CountingTool()
    coll = ToolCollection(tool)
    result = await coll.execute(
        name="counting", tool_input={"x": "1", "unknown": "2"}
    )
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
async def test_valid_call_executes_exactly_once():
    tool = CountingTool()
    coll = ToolCollection(tool)
    result = await coll.execute(name="counting", tool_input={"x": "1"})
    assert result == "ok:1"
    assert not isinstance(result, ToolFailure)
    assert tool._execute_calls == 1


@pytest.mark.asyncio
async def test_runtime_exception_converted_execute_once():
    tool = ExplodingTool()
    coll = ToolCollection(tool)
    result = await coll.execute(name="exploding", tool_input={"x": "1"})
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 1


@pytest.mark.asyncio
async def test_kwargs_tool_missing_required_rejected_execute_zero():
    tool = KwargsCountingTool()
    coll = ToolCollection(tool)
    result = await coll.execute(name="kwargs_counting", tool_input={})
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
async def test_kwargs_tool_wrong_type_rejected_execute_zero():
    tool = KwargsCountingTool()
    coll = ToolCollection(tool)
    result = await coll.execute(name="kwargs_counting", tool_input={"x": 123})
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
async def test_kwargs_tool_unknown_field_rejected_execute_zero():
    tool = KwargsCountingTool()
    coll = ToolCollection(tool)
    result = await coll.execute(
        name="kwargs_counting", tool_input={"x": "1", "y": "2"}
    )
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
async def test_non_dict_tool_input_rejected():
    coll = ToolCollection(NoArgTool())
    result = await coll.execute(name="noarg", tool_input="not-a-dict")
    assert isinstance(result, ToolFailure)


@pytest.mark.asyncio
async def test_none_tool_input_rejected():
    coll = ToolCollection(NoArgTool())
    result = await coll.execute(name="noarg", tool_input=None)
    assert isinstance(result, ToolFailure)


# --------------------------------------------------------------------------
# 二、结构化错误观测
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_structured_error_fields_on_toolerror():
    coll = ToolCollection(RejectingTool())
    result = await coll.execute(name="rejecting", tool_input={"x": "1"})
    assert isinstance(result, ToolFailure)
    assert result.status == "error"
    assert result.error_code == "TOOL_REJECTED"
    assert isinstance(result.retryable, bool) and result.retryable is False
    assert isinstance(result.hint, str) and result.hint
    # Task01 兼容字段保留
    assert result.error is not None
    assert result.output is None


@pytest.mark.asyncio
async def test_missing_required_error_code():
    coll = ToolCollection(CountingTool())
    result = await coll.execute(name="counting", tool_input={})
    assert isinstance(result, ToolFailure)
    assert result.error_code == "MISSING_REQUIRED_ARGUMENT"


@pytest.mark.asyncio
async def test_wrong_type_error_code():
    coll = ToolCollection(CountingTool())
    result = await coll.execute(name="counting", tool_input={"x": 123})
    assert result.error_code == "INVALID_ARGUMENT_TYPE"


@pytest.mark.asyncio
async def test_unknown_field_error_code():
    coll = ToolCollection(CountingTool())
    result = await coll.execute(name="counting", tool_input={"x": "1", "y": "2"})
    assert result.error_code == "UNEXPECTED_ARGUMENT"


@pytest.mark.asyncio
async def test_runtime_exception_error_code():
    coll = ToolCollection(ExplodingTool())
    result = await coll.execute(name="exploding", tool_input={"x": "1"})
    assert result.error_code == "TOOL_INTERNAL_ERROR"
    assert result.retryable is False


# --------------------------------------------------------------------------
# 三、retryable 与副作用联动（超时 × 副作用类型）
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_retryable_readonly_timeout_true():
    coll = ToolCollection(ReadOnlyTimeoutTool())
    result = await coll.execute(name="ro_timeout", tool_input={"x": "1"})
    assert isinstance(result, ToolFailure)
    assert result.error_code == "TIMEOUT"
    assert result.retryable is True


@pytest.mark.asyncio
async def test_retryable_write_timeout_false():
    coll = ToolCollection(WriteTimeoutTool())
    result = await coll.execute(name="write_timeout", tool_input={"x": "1"})
    assert isinstance(result, ToolFailure)
    assert result.error_code == "TIMEOUT"
    assert result.retryable is False


@pytest.mark.asyncio
async def test_retryable_idempotent_write_timeout_false():
    coll = ToolCollection(IdempotentWriteTimeoutTool())
    result = await coll.execute(name="idem_timeout", tool_input={"x": "1"})
    assert isinstance(result, ToolFailure)
    assert result.error_code == "TIMEOUT"
    assert result.retryable is False


# --------------------------------------------------------------------------
# 四、execute_all：校验 / 异常隔离 / 取消传播
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_execute_all_valid_executes_once():
    tool = NoArgTool()
    coll = ToolCollection(tool)
    results = await coll.execute_all()
    assert results == ["ok"]
    assert tool._execute_calls == 1


@pytest.mark.asyncio
async def test_execute_all_exception_isolation():
    tool = NoArgExplodingTool()
    coll = ToolCollection(tool)
    results = await coll.execute_all()
    assert len(results) == 1
    assert isinstance(results[0], ToolFailure)
    assert tool._execute_calls == 1


@pytest.mark.asyncio
async def test_execute_all_validation_rejects_required():
    tool = CountingTool()  # execute 需要 x，execute_all 无参调用
    coll = ToolCollection(tool)
    results = await coll.execute_all()
    assert len(results) == 1
    assert isinstance(results[0], ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
async def test_execute_all_three_tools_order_and_isolation():
    """正常/异常/正常三工具（不同名称）顺序注册：结果顺序、异常隔离、后续继续执行。"""
    t1 = NoArgTool()
    t2 = NoArgExplodingTool()
    t3 = ThirdNoArgTool()
    coll = ToolCollection(t1, t2, t3)
    results = await coll.execute_all()
    assert len(results) == 3
    assert results[0] == "ok" and not isinstance(results[0], ToolFailure)
    assert isinstance(results[1], ToolFailure)
    assert results[2] == "third-ok" and not isinstance(results[2], ToolFailure)
    assert t1._execute_calls == 1
    assert t2._execute_calls == 1
    assert t3._execute_calls == 1


@pytest.mark.asyncio
async def test_execute_all_middle_validation_failure_execute_zero():
    """中间工具缺必填参数：execute 不执行，返回结构化错误，后续工具继续。"""
    t1 = NoArgTool()
    t2 = CountingTool()  # 需要 x，execute_all 无参调用应被校验拦截
    t3 = ThirdNoArgTool()
    coll = ToolCollection(t1, t2, t3)
    results = await coll.execute_all()
    assert len(results) == 3
    assert results[0] == "ok"
    assert isinstance(results[1], ToolFailure)
    assert results[1].error_code == "MISSING_REQUIRED_ARGUMENT"
    assert results[2] == "third-ok"
    assert t2._execute_calls == 0
    assert t1._execute_calls == 1
    assert t3._execute_calls == 1


@pytest.mark.asyncio
async def test_execute_cancellation_propagates():
    tool = HangingTool()
    coll = ToolCollection(tool)
    task = asyncio.create_task(coll.execute(name="hanging", tool_input={}))
    await tool._started.wait()  # Event 同步工具启动，替代固定 sleep
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_execute_all_cancellation_propagates():
    tool = HangingTool()
    coll = ToolCollection(tool)
    task = asyncio.create_task(coll.execute_all())
    await tool._started.wait()  # Event 同步工具启动
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --------------------------------------------------------------------------
# 五、副作用元数据：静态声明 / 默认策略 / 动态分类 / 隔离 / 无 I/O
# --------------------------------------------------------------------------
def test_base_tool_side_effect_field_default():
    fields = BaseTool.model_fields
    assert "side_effect" in fields, "BaseTool 缺少 side_effect 字段"
    assert fields["side_effect"].default == "non_idempotent_write"


def test_static_side_effect_declaration_read_only():
    assert ReadOnlyTimeoutTool().side_effect == "read_only"


def test_get_side_effect_default_returns_static():
    tool = ReadOnlyTimeoutTool()
    assert tool.get_side_effect({}) == "read_only"


@pytest.mark.parametrize("value", ["read_only", "idempotent_write", "non_idempotent_write"])
def test_side_effect_three_legal_values(value):
    # PlainTool 不覆盖基类字段，通过构造参数设置三种合法值
    assert PlainTool(side_effect=value).side_effect == value


def test_illegal_side_effect_rejected():
    with pytest.raises(ValidationError):
        PlainTool(side_effect="not_a_valid_type")


@pytest.mark.asyncio
async def test_dynamic_side_effect_retryable_read():
    coll = ToolCollection(DynamicSideEffectTimeoutTool())
    result = await coll.execute(name="dyn_side_timeout", tool_input={"mode": "read"})
    assert result.error_code == "TIMEOUT"
    assert result.retryable is True


@pytest.mark.asyncio
async def test_dynamic_side_effect_retryable_write():
    coll = ToolCollection(DynamicSideEffectTimeoutTool())
    result = await coll.execute(name="dyn_side_timeout", tool_input={"mode": "write"})
    assert result.error_code == "TIMEOUT"
    assert result.retryable is False


def test_str_replace_editor_side_effect_view(tmp_path):
    editor = StrReplaceEditor(workspace_root=tmp_path)
    assert (
        editor.get_side_effect({"command": "view", "path": str(tmp_path / "x")})
        == "read_only"
    )


@pytest.mark.parametrize("command", ["create", "str_replace", "insert", "undo_edit"])
def test_str_replace_editor_side_effect_write_commands(tmp_path, command):
    editor = StrReplaceEditor(workspace_root=tmp_path)
    assert (
        editor.get_side_effect({"command": command, "path": str(tmp_path / "x")})
        == "non_idempotent_write"
    )


def test_str_replace_editor_side_effect_unknown_command_conservative(tmp_path):
    editor = StrReplaceEditor(workspace_root=tmp_path)
    assert (
        editor.get_side_effect({"command": "future_cmd", "path": "x"})
        == "non_idempotent_write"
    )


def test_str_replace_editor_side_effect_missing_command_conservative(tmp_path):
    editor = StrReplaceEditor(workspace_root=tmp_path)
    assert editor.get_side_effect({}) == "non_idempotent_write"
    assert editor.get_side_effect(None) == "non_idempotent_write"


def test_side_effect_state_isolation_across_calls(tmp_path):
    editor = StrReplaceEditor(workspace_root=tmp_path)
    before_history = dict(editor._file_history)
    r1 = editor.get_side_effect({"command": "view"})
    r2 = editor.get_side_effect({"command": "create"})
    r3 = editor.get_side_effect({"command": "view"})
    assert (r1, r2, r3) == (
        "read_only",
        "non_idempotent_write",
        "read_only",
    )
    assert editor._file_history == before_history
    assert editor.side_effect == "non_idempotent_write"  # 静态默认不被调用改写


def test_side_effect_classification_no_io(monkeypatch, tmp_path):
    editor = StrReplaceEditor(workspace_root=tmp_path)
    calls = []

    orig_read_text = Path.read_text
    orig_write_text = Path.write_text
    orig_get_operator = StrReplaceEditor._get_operator

    def spy_read_text(self, *args, **kwargs):
        calls.append("read_text")
        return orig_read_text(self, *args, **kwargs)

    def spy_write_text(self, *args, **kwargs):
        calls.append("write_text")
        return orig_write_text(self, *args, **kwargs)

    def spy_get_operator(self):
        calls.append("_get_operator")
        return orig_get_operator(self)

    # 仅监控内容 I/O 与工具接口，不全局 patch Path.exists/is_dir/glob（避免污染 pytest）
    monkeypatch.setattr(Path, "read_text", spy_read_text)
    monkeypatch.setattr(Path, "write_text", spy_write_text)
    monkeypatch.setattr(StrReplaceEditor, "_get_operator", spy_get_operator)

    editor.get_side_effect({"command": "view", "path": str(tmp_path / "x")})
    editor.get_side_effect({"command": "create", "path": str(tmp_path / "x")})
    assert calls == [], f"分类方法产生了 I/O 或工具接口调用: {calls}"


def test_to_param_does_not_leak_side_effect(tmp_path):
    editor = StrReplaceEditor(workspace_root=tmp_path)
    param = editor.to_param()
    assert set(param.keys()) == {"type", "function"}
    assert set(param["function"].keys()) == {"name", "description", "parameters"}
    assert "side_effect" not in str(param)


# --------------------------------------------------------------------------
# 六、Review 发现：动态 schema / terminate 回归 / 已有行为兼容
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_dynamic_schema_rejects_undeclared_top_level():
    tool = DynamicSchemaTool()
    coll = ToolCollection(tool)
    result = await coll.execute(
        name="dyn", tool_input={"payload": {"k": "v"}, "extra": "x"}
    )
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
async def test_dynamic_schema_allows_declared_dynamic_fields():
    tool = DynamicSchemaTool()
    coll = ToolCollection(tool)
    result = await coll.execute(name="dyn", tool_input={"payload": {"k": "v"}})
    assert result == "ok"
    assert tool._execute_calls == 1


@pytest.mark.asyncio
async def test_dynamic_schema_value_type_error():
    tool = DynamicSchemaTool()
    coll = ToolCollection(tool)
    result = await coll.execute(name="dyn", tool_input={"payload": {"k": 123}})
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
async def test_str_replace_editor_conditional_required_create(tmp_path, monkeypatch):
    editor = StrReplaceEditor(workspace_root=tmp_path)
    coll = ToolCollection(editor)
    target = tmp_path / "x.txt"

    calls = []
    orig_execute = StrReplaceEditor.execute

    async def spy_execute(self, *a, **k):
        calls.append(k)
        return await orig_execute(self, *a, **k)

    monkeypatch.setattr(StrReplaceEditor, "execute", spy_execute)

    result = await coll.execute(
        name="str_replace_editor",
        tool_input={"command": "create", "path": str(target)},
    )
    assert isinstance(result, ToolFailure)
    assert result.error_code == "MISSING_REQUIRED_ARGUMENT"
    assert calls == []  # execute 不得被调用
    assert not target.exists()  # 条件必填缺失时不得落盘


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_input_extra, missing_hint",
    [
        ({"command": "str_replace", "old_str": None}, "old_str"),
        ({"command": "insert", "insert_line": None, "new_str": None}, "insert_line"),
    ],
)
async def test_str_replace_editor_conditional_required_other_commands(
    tmp_path, monkeypatch, tool_input_extra, missing_hint
):
    editor = StrReplaceEditor(workspace_root=tmp_path)
    coll = ToolCollection(editor)
    target = tmp_path / "in.txt"
    target.write_text("hello\nworld")

    calls = []
    orig_execute = StrReplaceEditor.execute

    async def spy_execute(self, *a, **k):
        calls.append(k)
        return await orig_execute(self, *a, **k)

    monkeypatch.setattr(StrReplaceEditor, "execute", spy_execute)

    tool_input = {"path": str(target), **tool_input_extra}
    tool_input = {k: v for k, v in tool_input.items() if v is not None}
    result = await coll.execute(name="str_replace_editor", tool_input=tool_input)
    assert isinstance(result, ToolFailure)
    assert result.error_code == "MISSING_REQUIRED_ARGUMENT"
    assert missing_hint in result.hint
    assert calls == []  # execute 不得被调用


@pytest.mark.asyncio
async def test_empty_timeout_error_message_structured():
    coll = ToolCollection(EmptyTimeoutTool())
    result = await coll.execute(name="empty_timeout", tool_input={"x": "1"})
    assert isinstance(result, ToolFailure)
    assert result.status == "error"
    assert result.error_code == "TIMEOUT"
    assert isinstance(result.retryable, bool) and result.retryable is True
    assert isinstance(result.hint, str) and result.hint.strip()
    assert isinstance(result.error, str) and result.error.strip()
    assert str(result).startswith("Error: ")
    assert len(str(result)) > len("Error: ")


@pytest.mark.asyncio
async def test_empty_runtime_error_message_structured():
    coll = ToolCollection(EmptyRuntimeErrorTool())
    result = await coll.execute(name="empty_runtime", tool_input={"x": "1"})
    assert isinstance(result, ToolFailure)
    assert result.status == "error"
    assert result.error_code == "TOOL_INTERNAL_ERROR"
    assert result.retryable is False
    assert isinstance(result.hint, str) and result.hint.strip()
    assert isinstance(result.error, str) and result.error.strip()
    assert str(result).startswith("Error: ")


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_cls, name", [(NoSchemaTool, "no_schema"), (EmptySchemaTool, "empty_schema")])
async def test_missing_or_empty_schema_rejects_arguments(tool_cls, name):
    tool = tool_cls()
    coll = ToolCollection(tool)
    result = await coll.execute(name=name, tool_input={"anything": "x"})
    assert isinstance(result, ToolFailure)
    assert tool._execute_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_cls, name", [(NoSchemaTool, "no_schema"), (EmptySchemaTool, "empty_schema")])
async def test_missing_or_empty_schema_allows_no_args(tool_cls, name):
    tool = tool_cls()
    coll = ToolCollection(tool)
    result = await coll.execute(name=name, tool_input={})
    assert result == "ok"
    assert tool._execute_calls == 1


def test_toolfailure_old_style_compatible():
    r = ToolFailure(error="legacy failure")
    assert r.status == "error"
    assert r.error == "legacy failure"
    assert str(r).startswith("Error: ")
    assert "legacy failure" in str(r)


def test_toolfailure_status_is_literal_error():
    ann = ToolFailure.model_fields["status"].annotation
    assert get_args(ann) == ("error",)


def test_get_side_effect_return_type_reuses_side_effect_type():
    assert get_type_hints(BaseTool.get_side_effect)["return"] == SideEffectType
    assert get_type_hints(StrReplaceEditor.get_side_effect)["return"] == SideEffectType


@pytest.mark.asyncio
async def test_terminate_valid_is_success():
    coll = ToolCollection(Terminate())
    result = await coll.execute(name="terminate", tool_input={"status": "success"})
    assert not isinstance(result, ToolFailure)
    assert "success" in str(result)


@pytest.mark.asyncio
async def test_terminate_invalid_is_structured_failure():
    coll = ToolCollection(Terminate())
    result = await coll.execute(name="terminate", tool_input={})
    assert isinstance(result, ToolFailure)
    assert result.status == "error"
    assert result.error_code == "MISSING_REQUIRED_ARGUMENT"
    assert result.retryable is False


def test_toolresult_success_behavior_unchanged():
    # ToolResult 成功路径保持原字段语义（Task01/现有调用方兼容）
    r = ToolResult(output="hello")
    assert r.output == "hello"
    assert r.error is None
    assert str(r) == "hello"
