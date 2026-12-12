"""``GET /api/branding/loader``: the logo and its outline for the loading animation.

Open without signing in, because the sign-in page shows it too. It returns nothing but the company logo.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.services.branding.loader import loader_mark

router = APIRouter(prefix="/api/branding", tags=["branding"])


@router.get("/loader")
def loader():
    return JSONResponse(loader_mark(), headers={"Cache-Control": "private, max-age=86400"})
