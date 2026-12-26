"""OpenAI-style error bodies so standard SDKs surface them correctly."""
from fastapi.responses import JSONResponse


def error(status: int, message: str, type_: str, code: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, headers=headers,
                        content={"error": {"message": message, "type": type_, "code": code, "param": None}})