from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["Health"])


@router.get("/pipeline/health")
async def pipeline_health(request: Request):
    runtime = getattr(request.app.state, "normalization_runtime", None)
    if runtime is None:
        return JSONResponse({"state": "disabled"}, status_code=503)
    snapshot = runtime.snapshot()
    registry = snapshot.get("device_registry")
    registry_healthy = registry is None or registry.get("status") == "fresh"
    if not registry_healthy and snapshot["state"] == "running":
        snapshot["state"] = "degraded"
    return JSONResponse(snapshot, status_code=200 if snapshot["state"] == "running" and registry_healthy else 503)
