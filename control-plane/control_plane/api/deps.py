import hmac

from fastapi import Header, HTTPException, Request


def cp(request: Request):
    return request.app.state.cp


def admin(request: Request, authorization: str = Header(default="")) -> str:
    """Admin API auth: `Authorization: Bearer <TOMATO_ADMIN_TOKEN>`. Returns the actor for the audit log."""
    token = request.app.state.settings.admin_token
    supplied = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    if not token or not hmac.compare_digest(supplied, token):
        raise HTTPException(401, "Admin token required")
    return "admin"