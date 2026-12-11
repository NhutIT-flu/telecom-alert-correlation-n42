"""Rule configuration reads; DB enabled state is not a worker acknowledgment."""

import asyncio
from contextlib import asynccontextmanager
import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.schemas.rule_read import RulePage, RuleRevision, RuleSummary, decode_cursor, encode_cursor
from app.store.rule_read import RuleReadStore, RuleStoreUnavailable

router = APIRouter(prefix="/v1/rules", tags=["Rules"])


def unavailable():
    return HTTPException(503, detail={"code": "RULE_STORE_UNAVAILABLE"})


@asynccontextmanager
async def rule_read_lifespan(application):
    dsn = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    store = RuleReadStore(dsn) if dsn and dsn.strip() else None
    application.state.rule_read_store = store
    try:
        yield
    finally:
        application.state.rule_read_store = None
        if store is not None:
            await asyncio.to_thread(store.close)


def rule_store(request: Request):
    store = getattr(request.app.state, "rule_read_store", None)
    if store is None:
        raise unavailable()
    return store


Store = Annotated[RuleReadStore, Depends(rule_store)]
Limit = Annotated[int, Query(ge=1, le=100)]


def page_cursor(value, scope, count):
    try:
        return decode_cursor(value, scope, count)
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_RULE_CURSOR"}) from None


def page(rows, limit, scope, fields):
    if rows is None:
        raise HTTPException(404, detail={"code": "RULE_NOT_FOUND"})
    more = len(rows) > limit
    items = rows[:limit]
    cursor = encode_cursor(scope, [str(items[-1][field]) for field in fields]) if more else None
    return {"items": items, "has_more": more, "next_cursor": cursor}


@router.get("", response_model=RulePage[RuleSummary])
def list_rules(store: Store, limit: Limit = 50, cursor: str | None = None):
    after = page_cursor(cursor, "rules", 1)
    try:
        return page(store.rules(limit, after), limit, "rules", ["rule_key"])
    except RuleStoreUnavailable:
        raise unavailable() from None


@router.get("/{rule_key}/revisions", response_model=RulePage[RuleRevision])
def list_revisions(rule_key: str, store: Store, limit: Limit = 50, cursor: str | None = None):
    scope = "revisions:" + rule_key
    after = page_cursor(cursor, scope, 2)
    try:
        return page(store.revisions(rule_key, limit, after), limit, scope, ["version", "id"])
    except RuleStoreUnavailable:
        raise unavailable() from None


@router.get("/{rule_key}/revisions/{version}", response_model=RuleRevision)
def get_revision(rule_key: str, version: str, store: Store):
    try:
        row = store.detail(rule_key, version)
    except RuleStoreUnavailable:
        raise unavailable() from None
    if row is None:
        raise HTTPException(404, detail={"code": "RULE_REVISION_NOT_FOUND"})
    return row
