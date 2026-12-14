from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.settings import Settings, get_settings
from app.domain.public_config import PublicConfig

router = APIRouter(tags=["configuration"])


@router.get("/config", response_model=PublicConfig)
async def read_public_config(
    settings: Annotated[Settings, Depends(get_settings)],
) -> PublicConfig:
    return PublicConfig(
        max_upload_bytes=settings.max_upload_bytes,
        max_image_pixels_longest_side=settings.max_image_pixels_longest_side,
        max_references=settings.max_references,
        max_target_count=settings.max_target_count,
        allowed_mime_types=settings.allowed_mime_types,
        plan_ttl_hours=settings.plan_ttl_hours,
        preview_count=settings.preview_count,
    )
