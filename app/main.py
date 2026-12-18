from pathlib import Path
from typing import Any, Dict, Literal, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.errors import STATUS_BY_ERROR, ToolError
from app.service import TOOL_DEFINITIONS, ToolsService
from app.store import Store


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    caller_id: str = Field(min_length=1, max_length=50)
    role: Literal["teen", "parent", "coach"]
    args: Dict[str, Any]


def create_app(data_dir: Optional[Path] = None, action_log_path: Optional[Path] = None) -> FastAPI:
    root = Path(__file__).resolve().parent.parent
    resolved_data_dir = data_dir or root / "data"
    store = Store(resolved_data_dir, action_log_path)
    service = ToolsService(store)
    application = FastAPI(title="Alcovia Assistant Tools", version="1.0.0")
    application.state.store = store
    application.state.service = service

    @application.exception_handler(ToolError)
    async def handle_tool_error(request: Request, error: ToolError) -> JSONResponse:
        return JSONResponse(
            status_code=STATUS_BY_ERROR[error.code],
            content={
                "ok": False,
                "error": {"code": error.code, "message": error.message},
            },
        )

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, error: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error": {
                    "code": "invalid_request",
                    "message": "The request body is invalid or missing required fields.",
                },
            },
        )

    @application.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if error.status_code == 404 else "invalid_request"
        status_code = 404 if code == "not_found" else 400
        message = "Endpoint not found." if code == "not_found" else "The request is not valid."
        return JSONResponse(
            status_code=status_code,
            content={"ok": False, "error": {"code": code, "message": message}},
        )

    @application.get("/tools")
    async def get_tools() -> Any:
        return TOOL_DEFINITIONS

    @application.post("/tools/{tool_name}")
    async def call_tool(tool_name: str, payload: ToolRequest) -> Dict[str, Any]:
        result = service.invoke(
            tool_name,
            payload.caller_id,
            payload.role,
            payload.args,
        )
        return {"ok": True, "data": result}

    @application.post("/reset")
    async def reset() -> Dict[str, Any]:
        store.reset()
        return {"ok": True, "data": {}}

    return application


app = create_app()
