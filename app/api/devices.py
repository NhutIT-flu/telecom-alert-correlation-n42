import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, ValidationError, model_validator
import psycopg2

from app.api.admin_auth import require_admin_actor
from app.pipeline.device_cache import metadata_for_row
from app.schemas.device_registry import (
    DeviceCreateRequest,
    DeviceUpdateRequest,
    DeviceResponse,
    DeviceCreatedResponse,
    DeviceListResponse,
    StrictModel,
    TokenRotatedResponse,
)
from app.store.device_registry import DeviceConflictError, DeviceNotFoundError, UdpSourceOnlyError

router = APIRouter(prefix="/v1/devices", tags=["Device Registry"])
udp_router = APIRouter(prefix="/v1/udp-sources", tags=["UDP Syslog Sources"])
Actor = Annotated[str, Depends(require_admin_actor)]


def local_actor(request: Request) -> str:
    actor = getattr(request.state, "user_actor", None)
    if actor is None:
        raise HTTPException(401, detail={"code": "LOGIN_REQUIRED"})
    return actor["id"]


UdpActor = Annotated[str, Depends(local_actor)]


class UdpSourceCreate(StrictModel):
    hostname: str = Field(min_length=1, max_length=255)
    allowed_ips: list[str] = Field(min_length=1, max_length=32)
    status: Literal["active", "disabled"] = "active"


class UdpSourceUpdate(StrictModel):
    allowed_ips: list[str] | None = Field(default=None, min_length=1, max_length=32)
    status: Literal["active", "disabled"] | None = None

    @model_validator(mode="after")
    def validate_edit(self):
        fields = self.model_dump(exclude_unset=True)
        if not fields or any(value is None for value in fields.values()):
            raise ValueError("Provide an IP list or status")
        return self


class UdpSourceResponse(UdpSourceCreate):
    device_id: UUID


def udp_view(row):
    meta = metadata_for_row(row)
    return UdpSourceResponse(
        device_id=row["id"], hostname=row["hostname"], allowed_ips=meta.allowed_ips, status=meta.status
    )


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
    except UdpSourceOnlyError:
        raise HTTPException(409, detail={"code": "UDP_SOURCE_ONLY"}) from None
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


@udp_router.get("", response_model=list[UdpSourceResponse])
async def list_udp_sources(request: Request, actor: UdpActor):
    rows = await operation(request, "load_all")
    return [udp_view(row) for row in rows if metadata_for_row(row).channels == ["udp"]]


@udp_router.post("", response_model=UdpSourceResponse, status_code=201)
async def register_udp_source(payload: UdpSourceCreate, request: Request, actor: UdpActor):
    try:
        device = DeviceCreateRequest(**payload.model_dump(), channels=["udp"])
    except ValidationError as exc:
        raise HTTPException(
            422, detail=[{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        ) from None
    return udp_view(await operation(request, "create_udp_source", device, actor, refresh=True))


@udp_router.patch("/{device_id}", response_model=UdpSourceResponse)
async def update_udp_source(device_id: UUID, payload: UdpSourceUpdate, request: Request, actor: UdpActor):
    changes = DeviceUpdateRequest(**payload.model_dump(exclude_unset=True))
    return udp_view(await operation(request, "update_udp_source", device_id, changes, actor, refresh=True))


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
