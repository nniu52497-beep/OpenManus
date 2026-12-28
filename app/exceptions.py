class ToolError(Exception):
    """Raised when a tool encounters an error."""

    def __init__(self, message):
        self.message = message


class ToolValidationError(ToolError):
    """Raised when tool arguments fail schema validation.

    Carries a machine-readable error_code and an actionable hint, which
    ToolCollection uses to build the structured error observation.
    """

    def __init__(self, message: str, error_code: str, hint: str = ""):
        super().__init__(message)
        self.error_code = error_code
        self.hint = hint


class OpenManusError(Exception):
    """Base exception for all OpenManus errors"""


class TokenLimitExceeded(OpenManusError):
    """Exception raised when the token limit is exceeded"""
