import json
from abc import ABC, abstractmethod
from typing import Any, Dict, Literal, Optional, Union

import jsonschema
from pydantic import BaseModel, Field

from app.exceptions import ToolValidationError
from app.utils.logger import logger


SideEffectType = Literal["read_only", "idempotent_write", "non_idempotent_write"]


# class BaseTool(ABC, BaseModel):
#     name: str
#     description: str
#     parameters: Optional[dict] = None

#     class Config:
#         arbitrary_types_allowed = True

#     async def __call__(self, **kwargs) -> Any:
#         """Execute the tool with given parameters."""
#         return await self.execute(**kwargs)

#     @abstractmethod
#     async def execute(self, **kwargs) -> Any:
#         """Execute the tool with given parameters."""

#     def to_param(self) -> Dict:
#         """Convert tool to function call format."""
#         return {
#             "type": "function",
#             "function": {
#                 "name": self.name,
#                 "description": self.description,
#                 "parameters": self.parameters,
#             },
#         }


class ToolResult(BaseModel):
    """Represents the result of a tool execution."""

    output: Any = Field(default=None)
    error: Optional[str] = Field(default=None)
    base64_image: Optional[str] = Field(default=None)
    system: Optional[str] = Field(default=None)

    class Config:
        arbitrary_types_allowed = True

    def __bool__(self):
        return any(getattr(self, field) for field in self.__fields__)

    def __add__(self, other: "ToolResult"):
        def combine_fields(
            field: Optional[str], other_field: Optional[str], concatenate: bool = True
        ):
            if field and other_field:
                if concatenate:
                    return field + other_field
                raise ValueError("Cannot combine tool results")
            return field or other_field

        return ToolResult(
            output=combine_fields(self.output, other.output),
            error=combine_fields(self.error, other.error),
            base64_image=combine_fields(self.base64_image, other.base64_image, False),
            system=combine_fields(self.system, other.system),
        )

    def __str__(self):
        return f"Error: {self.error}" if self.error else self.output

    def replace(self, **kwargs):
        """Returns a new ToolResult with the given fields replaced."""
        # return self.copy(update=kwargs)
        return type(self)(**{**self.dict(), **kwargs})


class BaseTool(ABC, BaseModel):
    """Consolidated base class for all tools combining BaseModel and Tool functionality.

    Provides:
    - Pydantic model validation
    - Schema registration
    - Standardized result handling
    - Abstract execution interface

    Attributes:
        name (str): Tool name
        description (str): Tool description
        parameters (dict): Tool parameters schema
        _schemas (Dict[str, List[ToolSchema]]): Registered method schemas
    """

    name: str
    description: str
    parameters: Optional[dict] = None
    side_effect: SideEffectType = "non_idempotent_write"
    # _schemas: Dict[str, List[ToolSchema]] = {}

    class Config:
        arbitrary_types_allowed = True
        underscore_attrs_are_private = False

    # def __init__(self, **data):
    #     """Initialize tool with model validation and schema registration."""
    #     super().__init__(**data)
    #     logger.debug(f"Initializing tool class: {self.__class__.__name__}")
    #     self._register_schemas()

    # def _register_schemas(self):
    #     """Register schemas from all decorated methods."""
    #     for name, method in inspect.getmembers(self, predicate=inspect.ismethod):
    #         if hasattr(method, 'tool_schemas'):
    #             self._schemas[name] = method.tool_schemas
    #             logger.debug(f"Registered schemas for method '{name}' in {self.__class__.__name__}")

    def validate_arguments(self, arguments: Dict[str, Any]) -> None:
        """Validate arguments against the JSON Schema in `parameters`.

        Policy when `parameters` is None or an empty dict: no arguments are
        declared, so only an empty argument mapping is accepted; any argument
        is rejected as unexpected (never silently passed to execute).

        Raises ToolValidationError with a classified error_code when the
        arguments are missing required fields, have wrong types, or contain
        undeclared fields.
        """
        if not self.parameters:
            if arguments:
                raise ToolValidationError(
                    "This tool declares no parameters schema; no arguments are accepted.",
                    "UNEXPECTED_ARGUMENT",
                    "Remove all arguments when calling this tool.",
                )
            return
        schema = dict(self.parameters)
        schema.setdefault("additionalProperties", False)
        try:
            jsonschema.validate(instance=arguments, schema=schema)
        except jsonschema.ValidationError as exc:
            if exc.validator == "required":
                code, hint = "MISSING_REQUIRED_ARGUMENT", "Provide the missing required argument(s)."
            elif exc.validator == "additionalProperties":
                code, hint = "UNEXPECTED_ARGUMENT", "Remove the undeclared argument(s)."
            else:
                code, hint = "INVALID_ARGUMENT_TYPE", "Provide the argument(s) with the correct type/value."
            raise ToolValidationError(exc.message, code, hint) from None
        self.validate_tool_arguments(arguments)

    def validate_tool_arguments(self, arguments: Dict[str, Any]) -> None:
        """Optional hook for tool-specific pre-execution validation.

        Called after JSON Schema validation, before execute(). Subclasses may
        override to enforce conditional requirements (e.g. command-dependent
        mandatory fields). Raises ToolValidationError on failure.
        """
        return None

    def get_side_effect(self, arguments: Dict[str, Any]) -> SideEffectType:
        """Return the side-effect classification for (validated) arguments.

        Defaults to the tool's static declaration; subclasses may override to
        classify dynamically. Must be pure (no I/O, no state mutation).
        """
        return self.side_effect

    async def __call__(self, **kwargs) -> Any:
        """Validate arguments, then execute the tool."""
        self.validate_arguments(kwargs)
        return await self.execute(**kwargs)

    @abstractmethod
    async def execute(self, **kwargs) -> Any:
        """Execute the tool with given parameters."""

    def to_param(self) -> Dict:
        """Convert tool to function call format.

        Returns:
            Dictionary with tool metadata in OpenAI function calling format
        """
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    # def get_schemas(self) -> Dict[str, List[ToolSchema]]:
    #     """Get all registered tool schemas.

    #     Returns:
    #         Dict mapping method names to their schema definitions
    #     """
    #     return self._schemas

    def success_response(self, data: Union[Dict[str, Any], str]) -> ToolResult:
        """Create a successful tool result.

        Args:
            data: Result data (dictionary or string)

        Returns:
            ToolResult with success=True and formatted output
        """
        if isinstance(data, str):
            text = data
        else:
            text = json.dumps(data, indent=2)
        logger.debug(f"Created success response for {self.__class__.__name__}")
        return ToolResult(output=text)

    def fail_response(self, msg: str) -> ToolResult:
        """Create a failed tool result.

        Args:
            msg: Error message describing the failure

        Returns:
            ToolResult with success=False and error message
        """
        logger.debug(f"Tool {self.__class__.__name__} returned failed result: {msg}")
        return ToolResult(error=msg)


class CLIResult(ToolResult):
    """A ToolResult that can be rendered as a CLI output."""


class ToolFailure(ToolResult):
    """A ToolResult that represents a failure (structured error observation).

    Fields:
        status: fixed "error".
        error_code: machine-readable error category.
        retryable: whether the system may deterministically replay the call.
        hint: actionable correction hint for the model.
    """

    status: Literal["error"] = "error"
    error_code: Optional[str] = None
    retryable: bool = False
    hint: str = ""

    def __str__(self):
        message = (self.error or "").strip() or (self.output or "").strip()
        if not message:
            message = self.error_code or "Tool call failed"
        text = f"Error: {message}"
        if self.hint:
            text = f"{text} (hint: {self.hint})"
        return text
