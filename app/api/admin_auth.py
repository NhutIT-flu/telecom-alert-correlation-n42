"""Return the audited human actor after route policy authorization."""

from fastapi import HTTPException, Request
import ipaddress
import os


async def require_admin_actor(request: Request) -> str:
    if request.app.state.user_auth_mode == "local":
        actor = getattr(request.state, "user_actor", None)
        if actor is None:
            raise HTTPException(401, detail={"code": "LOGIN_REQUIRED"})
        return actor["id"]
    if os.getenv("N42_LAB_ALLOW_PROTOTYPE_ADMIN", "false") == "true":
        try:
            if request.client and ipaddress.ip_address(request.client.host).is_loopback:
                return "prototype-admin"
        except ValueError:
            pass
    raise HTTPException(403, detail={"code": "ADMIN_AUTH_REQUIRED"})
