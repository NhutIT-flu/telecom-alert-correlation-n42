"""Local user login and session endpoints."""

import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
import psycopg2

from app.security import local_auth

router = APIRouter(prefix="/auth", tags=["User Authentication"])


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=1, max_length=1024)


class Activation(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    temporary_password: str
    new_password: str = Field(min_length=15, max_length=1024)


class PasswordChange(BaseModel):
    old_password: str
    new_password: str = Field(min_length=15, max_length=1024)


def _local():
    if os.getenv("N42_USER_AUTH_MODE") != "local":
        raise HTTPException(404, detail={"code": "USER_AUTH_DISABLED"})


@router.post("/login")
def login(body: Credentials, request: Request):
    _local()
    if request.headers.get("origin") != os.getenv("N42_USER_AUTH_ORIGIN"):
        raise HTTPException(403, detail={"code": "INVALID_ORIGIN"})
    try:
        result = local_auth.login(body.username, body.password)
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "AUTH_STORE_UNAVAILABLE"}) from None
    if result is None:
        raise HTTPException(401, detail={"code": "INVALID_CREDENTIALS"})
    token, csrf, user = result
    response = JSONResponse({"user": user})
    cookie_name, secure = local_auth.cookie_settings()
    response.set_cookie(cookie_name, token, max_age=8 * 3600, secure=secure, httponly=True, samesite="lax", path="/")
    response.set_cookie("n42_csrf", csrf, max_age=8 * 3600, secure=secure, httponly=False, samesite="lax", path="/")
    return response


@router.post("/activate")
def activate(body: Activation, request: Request):
    _local()
    if request.headers.get("origin") != os.getenv("N42_USER_AUTH_ORIGIN"):
        raise HTTPException(403, detail={"code": "INVALID_ORIGIN"})
    try:
        activated = local_auth.activate_user(body.username, body.temporary_password, body.new_password)
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "AUTH_STORE_UNAVAILABLE"}) from None
    if not activated:
        raise HTTPException(401, detail={"code": "INVALID_CREDENTIALS"})
    return {"status": "activated"}


@router.get("/me")
def me(request: Request):
    _local()
    actor = getattr(request.state, "user_actor", None)
    if actor is None:
        raise HTTPException(401, detail={"code": "LOGIN_REQUIRED"})
    return {"id": actor["id"], "username": actor["username"], "roles": actor["roles"]}


@router.post("/logout")
def logout(request: Request):
    _local()
    actor = getattr(request.state, "user_actor", None)
    if actor is None:
        raise HTTPException(401, detail={"code": "LOGIN_REQUIRED"})
    try:
        local_auth.logout(request.cookies[local_auth.cookie_settings()[0]], actor)
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "AUTH_STORE_UNAVAILABLE"}) from None
    response = JSONResponse({"status": "logged_out"})
    response.delete_cookie(local_auth.cookie_settings()[0], path="/")
    response.delete_cookie("n42_csrf", path="/")
    return response


@router.post("/change-password")
def change_password(body: PasswordChange, request: Request):
    _local()
    actor = getattr(request.state, "user_actor", None)
    if actor is None:
        raise HTTPException(401, detail={"code": "LOGIN_REQUIRED"})
    try:
        changed = local_auth.change_password(actor, body.old_password, body.new_password)
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "AUTH_STORE_UNAVAILABLE"}) from None
    if not changed:
        raise HTTPException(401, detail={"code": "INVALID_CREDENTIALS"})
    response = JSONResponse({"status": "password_changed"})
    response.delete_cookie(local_auth.cookie_settings()[0], path="/")
    response.delete_cookie("n42_csrf", path="/")
    return response
