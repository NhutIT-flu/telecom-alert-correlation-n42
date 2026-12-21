"""Render request validation failures even when the input contains lone surrogates."""

import json

from fastapi import Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError


async def request_validation_handler(request: Request, exc: RequestValidationError) -> Response:
    # ASCII JSON escapes preserve invalid input in diagnostics without trying to
    # encode a lone surrogate as UTF-8. Keep the standard FastAPI error envelope.
    return Response(
        content=json.dumps(jsonable_encoder({"detail": exc.errors()}), ensure_ascii=True),
        status_code=422,
        media_type="application/json",
    )
