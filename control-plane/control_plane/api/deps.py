import hmac

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

# auto_error=False: we return our own 401 message. Also gives Swagger UI its "Authorize" button.
_bearer = HTTPBearer(auto_error=False, scheme_name="AdminToken",
                     description="TOMATO_ADMIN_TOKEN (the same token you use to log in to the admin UI)")


def cp(request: Request):
    return request.app.state.cp


def admin(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> str:
    """Admin API auth: `Authorization: Bearer <TOMATO_ADMIN_TOKEN>`. Returns the actor for the audit log."""
    token = request.app.state.settings.admin_token
    supplied = creds.credentials.strip() if creds else ""
    if not token or not hmac.compare_digest(supplied.encode(), token.encode()):
        raise HTTPException(401, "Admin token required")
    return "admin"