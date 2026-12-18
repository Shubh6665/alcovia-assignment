from typing import Literal

ErrorCode = Literal["forbidden", "not_found", "invalid_request", "needs_clarification"]


class ToolError(Exception):
    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


STATUS_BY_ERROR = {
    "forbidden": 403,
    "not_found": 404,
    "invalid_request": 400,
    "needs_clarification": 409,
}
