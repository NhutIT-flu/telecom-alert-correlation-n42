"""Prototype authorization seam; replace this dependency when account RBAC is added."""

from fastapi import Request


async def require_admin_actor(request: Request) -> str:
    return "prototype-admin"
