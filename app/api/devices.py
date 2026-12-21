import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
import psycopg2

from app.api.admin_auth import require_admin_actor
from app.pipeline.device_cache import metadata_for_row
from app.schemas.device_registry import (
    DeviceCreateRequest,
    DeviceUpdateRequest,
    DeviceResponse,
    DeviceCreatedResponse,
    DeviceListResponse,
    TokenRotatedResponse,
)
from app.store.device_registry import DeviceConflictError, DeviceNotFoundError

router = APIRouter(prefix="/v1/devices", tags=["Device Registry"])
Actor = Annotated[str, Depends(require_admin_actor)]


def registry(request):
    store = getattr(request.app.state, "device_registry_store", None)
    cache = getattr(request.app.state, "device_registry_cache", None)
    if store is None or cache is None:
        raise HTTPException(503, detail="Device registry is unavailable")
    return store, cache


def view(row):
    meta = metadata_for_row(row)
    return DeviceResponse(
        device_id=row["id"],
        hostname=row["hostname"],
        status=meta.status,
        vendor=meta.vendor,
        description=meta.description,
        allowed_ips=meta.allowed_ips,
        channels=meta.channels,
        token_prefix=meta.auth.token_prefix,
        time_policy=meta.time_policy,
        interface_layer=meta.interface_layer,
        created_at=row["created_at"],
        updated_at=meta.updated_at,
    )


async def operation(request, method, *args, refresh=False):
    store, cache = registry(request)
    try:
        result = await asyncio.to_thread(getattr(store, method), *args)
    except DeviceConflictError as exc:
        raise HTTPException(409, detail={"code": "DEVICE_CONFLICT", exc.field: exc.value}) from None
    except DeviceNotFoundError:
        raise HTTPException(404, detail="Device not found") from None
    except ValidationError as exc:
        raise HTTPException(
            422, detail=[{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        ) from None
    except psycopg2.Error:
        raise HTTPException(503, detail="Device registry is unavailable") from None
    if refresh:
        try:
            await cache.reload_from_db()
        except Exception:
            raise HTTPException(
                503, detail="Device change committed but cache refresh failed; read device state before retrying"
            ) from None
    return result


@router.post("", response_model=DeviceCreatedResponse, status_code=201)
async def register_device(payload: DeviceCreateRequest, request: Request, actor: Actor):
    row, token = await operation(request, "create", payload, actor, refresh=True)
    return DeviceCreatedResponse(**view(row).model_dump(), device_token=token)


@router.get("", response_model=DeviceListResponse)
async def list_devices(
    request: Request,
    actor: Actor,
    status: Literal["active", "disabled"] | None = None,
    vendor: str | None = None,
    q: str | None = None,
):
    rows = await operation(request, "load_all")
    items = [view(row) for row in rows]
    if status:
        items = [item for item in items if item.status == status]
    vendor = vendor.strip().lower() if vendor is not None else None
    if vendor:
        items = [item for item in items if item.vendor == vendor]
    if q:
        query = q.casefold()
        items = [
            item
            for item in items
            if query in item.hostname.casefold() or any(query in ip.casefold() for ip in item.allowed_ips)
        ]
    return DeviceListResponse(items=items, total=len(items))


@router.get("/{device_id}", response_model=DeviceResponse)
async def get_device(device_id: UUID, request: Request, actor: Actor):
    return view(await operation(request, "get", device_id))


@router.patch("/{device_id}", response_model=DeviceResponse)
async def update_device(device_id: UUID, payload: DeviceUpdateRequest, request: Request, actor: Actor):
    if not payload.model_fields_set:
        raise HTTPException(400, detail="Device patch must not be empty")
    return view(await operation(request, "update", device_id, payload, actor, refresh=True))


@router.post("/{device_id}/rotate-token", response_model=TokenRotatedResponse)
async def rotate_device_token(device_id: UUID, request: Request, actor: Actor):
    row, token = await operation(request, "rotate", device_id, actor, refresh=True)
    auth = metadata_for_row(row).auth
    return TokenRotatedResponse(
        device_id=device_id,
        hostname=row["hostname"],
        token_prefix=auth.token_prefix,
        device_token=token,
        rotated_at=auth.rotated_at,
    )
