"""Task 02 — ToolCallAgent 特殊工具状态回归（隔离重型依赖）。

stub 仅在 `_isolated_agent_modules()` 上下文内安装，退出时完整恢复 sys.modules，
不污染其他测试模块。保留真实的 ToolCallAgent.execute_tool 与
_handle_special_tool 逻辑，仅 mock available_tools 的返回结果。

验证：
- 返回 ToolFailure 时，RUNNING 状态必须保持不变；
- 合法 terminate（status=success / status=failure）时进入 FINISHED。
"""

import contextlib
import importlib
import json
import sys
import types

import pytest


# --------------------------------------------------------------------------
# 重型依赖最小 stub（仅在上下文内安装）
# --------------------------------------------------------------------------
def _install_stubs() -> None:
    def mkmod(name):
        m = types.ModuleType(name)
        m.__task02_stub__ = True
        sys.modules[name] = m
        return m

    tk = mkmod("tiktoken")
    tk.get_encoding = lambda *a, **k: None
    tk.encoding_for_model = lambda *a, **k: None

    class _Exc(Exception):
        pass

    class _DummyClient:
        def __init__(self, *a, **k):
            pass

    oai = mkmod("openai")
    for n in ("APIError", "AuthenticationError", "OpenAIError", "RateLimitError"):
        setattr(oai, n, _Exc)
    oai.AsyncOpenAI = _DummyClient
    oai.AsyncAzureOpenAI = _DummyClient

    ot = mkmod("openai.types")
    oc = mkmod("openai.types.chat")
    oc.ChatCompletion = type("ChatCompletion", (), {})
    oc.ChatCompletionMessage = type("ChatCompletionMessage", (), {})
    oai.types = ot
    ot.chat = oc

    mkmod("boto3")

    mcp = mkmod("mcp")
    mcp.ClientSession = type("ClientSession", (), {})
    mcp.StdioServerParameters = type("StdioServerParameters", (), {})
    mc = mkmod("mcp.client")
    msse = mkmod("mcp.client.sse")
    mstd = mkmod("mcp.client.stdio")
    msse.sse_client = lambda *a, **k: None
    mstd.stdio_client = lambda *a, **k: None
    mt = mkmod("mcp.types")
    mt.ImageContent = type("ImageContent", (), {})
    mt.ListToolsResult = type("ListToolsResult", (), {})
    mt.TextContent = type("TextContent", (), {})
    mcp.client = mc
    mc.sse = msse
    mc.stdio = mstd
    mcp.types = mt


@contextlib.contextmanager
def _isolated_agent_modules():
    """在临时 sys.modules 环境中导入 ToolCallAgent，退出时完整恢复。"""
    saved = dict(sys.modules)
    try:
        _install_stubs()
        for mod in list(sys.modules):
            if mod == "app.agent" or mod.startswith("app.agent."):
                del sys.modules[mod]
        toolcall_mod = importlib.import_module("app.agent.toolcall")
        schema_mod = importlib.import_module("app.schema")
        base_mod = importlib.import_module("app.tool.base")
        yield (
            toolcall_mod.ToolCallAgent,
            schema_mod.AgentState,
            schema_mod.ToolCall,
            schema_mod.Function,
            base_mod.ToolFailure,
        )
    finally:
        for name in list(sys.modules):
            if name not in saved:
                del sys.modules[name]
        sys.modules.update(saved)


class _FakeCollection:
    """Mock available_tools：只返回预设结果。"""

    def __init__(self, result):
        self.tool_map = {"terminate": object()}
        self._result = result

    async def execute(self, *, name, tool_input):
        return self._result


@pytest.fixture
def agent_env():
    with _isolated_agent_modules() as env:
        yield env


def _make_agent(env, result):
    ToolCallAgent, AgentState, ToolCall, Function, ToolFailure = env
    return ToolCallAgent.model_construct(
        name="test",
        state=AgentState.RUNNING,
        special_tool_names=["terminate"],
        available_tools=_FakeCollection(result),
        llm=None,
        memory=None,
        current_step=0,
        max_steps=10,
    )


def _terminate_call(env, status: str):
    _, _, ToolCall, Function, _ = env
    return ToolCall(
        id="call_1",
        function=Function(name="terminate", arguments=json.dumps({"status": status})),
    )


@pytest.mark.asyncio
async def test_terminate_toolfailure_keeps_running(agent_env):
    """ToolFailure 结果不得触发 _handle_special_tool 置 FINISHED。"""
    ToolCallAgent, AgentState, _, _, ToolFailure = agent_env
    agent = _make_agent(agent_env, ToolFailure(error="invalid terminate arguments"))
    await agent.execute_tool(_terminate_call(agent_env, "success"))
    assert agent.state == AgentState.RUNNING


@pytest.mark.asyncio
async def test_terminate_success_status_finishes(agent_env):
    ToolCallAgent, AgentState, _, _, _ = agent_env
    agent = _make_agent(
        agent_env, "The interaction has been completed with status: success"
    )
    await agent.execute_tool(_terminate_call(agent_env, "success"))
    assert agent.state == AgentState.FINISHED


@pytest.mark.asyncio
async def test_terminate_failure_status_finishes(agent_env):
    ToolCallAgent, AgentState, _, _, _ = agent_env
    agent = _make_agent(
        agent_env, "The interaction has been completed with status: failure"
    )
    await agent.execute_tool(_terminate_call(agent_env, "failure"))
    assert agent.state == AgentState.FINISHED


def test_stub_scope_restored_no_pollution():
    """退出隔离上下文后，sys.modules 不得残留 stub 或临时导入的 agent 模块。"""
    with _isolated_agent_modules():
        assert getattr(sys.modules.get("tiktoken"), "__task02_stub__", False) is True
        assert "app.agent.toolcall" in sys.modules

    for name in ("tiktoken", "openai", "boto3", "mcp", "app.agent.toolcall"):
        mod = sys.modules.get(name)
        assert not getattr(mod, "__task02_stub__", False), f"stub 泄漏: {name}"
        if name == "app.agent.toolcall":
            assert mod is None, "临时导入的 agent 模块泄漏到全局 sys.modules"
