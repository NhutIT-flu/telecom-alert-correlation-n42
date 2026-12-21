"""Restricted account provisioning and role administration."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
import psycopg2

from app.security import local_auth

router = APIRouter(prefix="/v1/users", tags=["User Administration"])


class NewUser(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    display_name: str = Field(min_length=1, max_length=160)
    roles: tuple[str, ...] = Field(min_length=1)


class RolesChange(BaseModel):
    roles: tuple[str, ...] = Field(min_length=1)


@router.get("")
def list_accounts(request: Request):
    _actor(request)
    try:
        return {"items": local_auth.list_users()}
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "AUTH_STORE_UNAVAILABLE"}) from None


def _actor(request):
    actor = getattr(request.state, "user_actor", None)
    if actor is None:
        raise HTTPException(401, detail={"code": "LOGIN_REQUIRED"})
    return actor


@router.post("", status_code=201)
def create(body: NewUser, request: Request):
    actor = _actor(request)
    try:
        user_id, temporary = local_auth.provision_user(body.username, body.display_name, body.roles, actor["id"])
    except local_auth.AdminAlreadyExistsError:
        raise HTTPException(409, detail={"code": "ADMIN_ALREADY_EXISTS"}) from None
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_USER"}) from None
    except psycopg2.errors.UniqueViolation:
        raise HTTPException(409, detail={"code": "USER_EXISTS"}) from None
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "AUTH_STORE_UNAVAILABLE"}) from None
    return {"id": user_id, "temporary_password": temporary}


@router.put("/{user_id}/roles")
def change_roles(user_id: UUID, body: RolesChange, request: Request):
    actor = _actor(request)
    try:
        local_auth.set_user_roles(str(user_id), body.roles, actor["id"])
    except local_auth.AdminAlreadyExistsError:
        raise HTTPException(409, detail={"code": "ADMIN_ALREADY_EXISTS"}) from None
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_USER_OR_ROLES"}) from None
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "AUTH_STORE_UNAVAILABLE"}) from None
    return {"status": "updated"}


@router.post("/{user_id}/disable")
def disable(user_id: UUID, request: Request):
    actor = _actor(request)
    try:
        local_auth.disable_user(str(user_id), actor["id"])
    except ValueError:
        raise HTTPException(409, detail={"code": "INVALID_USER_STATE"}) from None
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "AUTH_STORE_UNAVAILABLE"}) from None
    return {"status": "disabled"}
