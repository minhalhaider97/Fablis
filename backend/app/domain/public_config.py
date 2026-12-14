from pydantic import BaseModel, ConfigDict, Field


class PublicConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    max_upload_bytes: int = Field(gt=0)
    max_image_pixels_longest_side: int = Field(gt=0)
    max_references: int = Field(gt=0)
    max_target_count: int = Field(gt=0)
    allowed_mime_types: tuple[str, ...]
    plan_ttl_hours: int = Field(gt=0)
    preview_count: int = Field(ge=1, le=8)
