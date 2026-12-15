"""Return the audited human actor after route policy authorization."""

from fastapi import HTTPException, Request


async def require_admin_actor(request: Request) -> str:
    if request.app.state.user_auth_mode == "local":
        actor = getattr(request.state, "user_actor", None)
        if actor is None:
            raise HTTPException(401, detail={"code": "LOGIN_REQUIRED"})
        return actor["id"]
    return "prototype-admin"
