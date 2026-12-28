"""Collection classes for managing multiple tools."""
from typing import Any, Dict, List

from app.exceptions import ToolError, ToolValidationError
from app.logger import logger
from app.tool.base import BaseTool, ToolFailure, ToolResult


class ToolCollection:
    """A collection of defined tools."""

    class Config:
        arbitrary_types_allowed = True

    def __init__(self, *tools: BaseTool):
        self.tools = tools
        self.tool_map = {tool.name: tool for tool in tools}

    def __iter__(self):
        return iter(self.tools)

    def to_params(self) -> List[Dict[str, Any]]:
        return [tool.to_param() for tool in self.tools]

    async def _execute(self, tool: BaseTool, tool_input: Dict[str, Any]) -> ToolResult:
        """统一执行并转换错误（参数展开后）。CancelledError 不被捕获。"""
        try:
            return await tool(**tool_input)
        except ToolValidationError as e:
            return ToolFailure(
                error=e.message.strip() or f"Invalid arguments for tool '{tool.name}'",
                error_code=e.error_code,
                retryable=False,
                hint=e.hint or "Check the arguments against the tool schema.",
            )
        except ToolError as e:
            return ToolFailure(
                error=(e.message or "").strip()
                or f"Tool '{tool.name}' rejected the request",
                error_code="TOOL_REJECTED",
                retryable=False,
                hint="The tool rejected the request; adjust the arguments and retry.",
            )
        except TimeoutError as e:
            side_effect = tool.get_side_effect(tool_input or {})
            return ToolFailure(
                error=str(e).strip() or f"Tool '{tool.name}' timed out",
                error_code="TIMEOUT",
                retryable=(side_effect == "read_only"),
                hint="The tool timed out; only read-only calls may be retried.",
            )
        except Exception as e:
            reason = str(e).strip() or type(e).__name__
            return ToolFailure(
                error=f"Tool '{tool.name}' failed: {reason}",
                error_code="TOOL_INTERNAL_ERROR",
                retryable=False,
                hint="Inspect the tool input; this error is not automatically retryable.",
            )

    async def execute(
        self, *, name: str, tool_input: Dict[str, Any] = None
    ) -> ToolResult:
        tool = self.tool_map.get(name)
        if not tool:
            return ToolFailure(
                error=f"Tool {name} is invalid",
                error_code="TOOL_NOT_FOUND",
                retryable=False,
                hint=f"Available tools: {list(self.tool_map)}",
            )
        if not isinstance(tool_input, dict):
            return ToolFailure(
                error="tool_input must be a dict",
                error_code="INVALID_ARGUMENT_TYPE",
                retryable=False,
                hint="Provide arguments as a JSON object.",
            )
        return await self._execute(tool, tool_input)

    async def execute_all(self) -> List[ToolResult]:
        """Execute all tools in the collection sequentially."""
        results = []
        for tool in self.tools:
            results.append(await self._execute(tool, {}))
        return results

    def get_tool(self, name: str) -> BaseTool:
        return self.tool_map.get(name)

    def add_tool(self, tool: BaseTool):
        """Add a single tool to the collection.

        If a tool with the same name already exists, it will be skipped and a warning will be logged.
        """
        if tool.name in self.tool_map:
            logger.warning(f"Tool {tool.name} already exists in collection, skipping")
            return self

        self.tools += (tool,)
        self.tool_map[tool.name] = tool
        return self

    def add_tools(self, *tools: BaseTool):
        """Add multiple tools to the collection.

        If any tool has a name conflict with an existing tool, it will be skipped and a warning will be logged.
        """
        for tool in tools:
            self.add_tool(tool)
        return self
