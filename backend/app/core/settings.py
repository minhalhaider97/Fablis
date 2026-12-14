from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="FABLIS_",
        extra="ignore",
    )

    app_name: str = "FABLIS API"
    environment: Literal["development", "test", "staging", "production"] = "development"
    api_v1_prefix: str = "/api/v1"
    app_origins: tuple[str, ...] = ("http://localhost:3000",)

    max_upload_bytes: int = 25 * 1024 * 1024
    max_image_pixels_longest_side: int = 8_000
    max_references: int = 100
    max_target_count: int = 50_000
    allowed_mime_types: tuple[str, ...] = ("image/jpeg", "image/png", "image/webp")
    plan_ttl_hours: int = 72
    preview_count: int = 5
    api_requests_per_user_per_minute: int = Field(default=600, ge=1, le=1_000_000)
    upload_requests_per_user_per_minute: int = Field(default=120, ge=1, le=1_000_000)
    plan_creations_per_workspace_per_hour: int = Field(default=20, ge=1, le=100_000)
    max_concurrent_compute_jobs: int = Field(default=5, ge=1, le=10_000)
    database_url: str = "postgresql+asyncpg://datalift_app:fablis_dev_app@localhost:5432/fablis"
    storage_path: str = "./storage"
    redis_url: str = "redis://redis:6379/0"
    jwt_secret: str = "development-only-change-before-deploying-fablis"
    cookie_secure: bool = False
    oauth_google_client_id: str = ""
    oauth_google_client_secret: str = ""
    oauth_github_client_id: str = ""
    oauth_github_client_secret: str = ""
    s3_endpoint: str = "http://minio:9000"
    s3_public_endpoint: str = "http://localhost:9000"
    s3_bucket: str = "fablis"
    s3_access_key: str = "fablis"
    s3_secret_key: str = "fablis_dev_storage"
    gpu_enabled: bool = False
    cloudflare_workers_ai_free_enabled: bool = False
    generation_provider: Literal["auto", "gpu", "cloudflare_workers_ai"] = "auto"
    cloudflare_account_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "FABLIS_CLOUDFLARE_ACCOUNT_ID", "FABLIS_CLOUDFARE_ACCOUNT_ID"
        ),
    )
    cloudflare_api_token: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("FABLIS_CLOUDFLARE_API_TOKEN", "FABLIS_CLOUDFARE_API_KEY"),
    )
    cloudflare_model_id_schnell: Literal["", "@cf/black-forest-labs/flux-1-schnell"] = Field(
        default="",
        validation_alias=AliasChoices(
            "FABLIS_CLOUDFLARE_MODEL_ID_SCHNELL", "FABLIS_CLOUDFARE_MODEL_ID_SCHNELL"
        ),
    )
    cloudflare_model_id_klein: Literal["@cf/black-forest-labs/flux-2-klein-4b"] = Field(
        default="@cf/black-forest-labs/flux-2-klein-4b",
        validation_alias=AliasChoices(
            "FABLIS_CLOUDFLARE_MODEL_ID_KLEIN", "FABLIS_CLOUDFARE_MODEL_ID_KLIEN"
        ),
    )
    verifier_url: str = ""
    vlm_enabled: bool = False
    vlm_provider: Literal["ollama"] = "ollama"
    vlm_model: Literal["qwen2.5vl:3b"] = "qwen2.5vl:3b"
    vlm_model_revision: str = ""
    vlm_max_concurrency: int = Field(default=1, ge=1, le=4)
    vlm_base_url: str = "http://host.docker.internal:11434"
    vlm_timeout_seconds: int = Field(default=180, ge=1, le=600)
    vlm_max_calls: int = Field(default=20, ge=0, le=1000)
    vlm_max_tokens: int = Field(default=60000, ge=0, le=4000000)
    vlm_max_references: int = Field(default=2, ge=1, le=4)
    planner_graph_mode: Literal["legacy", "shadow", "enabled"] = "enabled"
    planner_max_calls: int = Field(default=6, ge=0, le=100)
    planner_max_tokens: int = Field(default=30000, ge=0, le=500000)
    planner_max_cost_usd: Decimal | None = Field(default=None, gt=0)
    planner_input_usd_per_million: Decimal | None = Field(default=None, ge=0)
    planner_output_usd_per_million: Decimal | None = Field(default=None, ge=0)
    planner_semantic_autoroute: bool = False
    planner_semantic_retrieval: bool = True
    verifier_localization_enabled: bool = False
    verifier_max_calls: int = Field(default=1000, ge=0, le=100000)
    verifier_max_tokens: int = Field(default=4000000, ge=0, le=100000000)
    gpu_advanced_enabled: bool = False
    gpu_provider: Literal["kaggle", "local", "runpod"] = "kaggle"
    gpu_lease_seconds: int = Field(default=180, ge=30, le=1800)
    gpu_max_attempts: int = Field(default=3, ge=1, le=10)
    gpu_allowed_models: tuple[str, ...] = ("stabilityai/stable-diffusion-xl-base-1.0",)
    gpu_model: Literal["stabilityai/stable-diffusion-xl-base-1.0", "SG161222/RealVisXL_V5.0"] = (
        "stabilityai/stable-diffusion-xl-base-1.0"
    )
    ollama_planning_enabled: bool = False
    external_inference_enabled: bool = True
    ollama_base_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout_seconds: int = Field(default=180, ge=30, le=600)
    planner_provider: str = Field(
        default="groq", validation_alias=AliasChoices("PLANNER_PROVIDER", "FABLIS_PLANNER_PROVIDER")
    )
    planner_model: str = Field(
        default="qwen/qwen3.8-27b",
        validation_alias=AliasChoices("PLANNER_MODEL", "FABLIS_PLANNER_MODEL"),
    )
    planner_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("PLANNER_API_KEY", "FABLIS_PLANNER_API_KEY", "GROQ_API_KEY"),
    )
    planner_base_url: str = Field(
        default="https://api.groq.com/openai/v1",
        validation_alias=AliasChoices("PLANNER_BASE_URL", "FABLIS_PLANNER_BASE_URL"),
    )

    def validate_deployment(self):
        if self.environment not in {"staging", "production"}:
            return
        invalid = []
        if len(self.jwt_secret) < 32 or self.jwt_secret.startswith("development-"):
            invalid.append("jwt_secret")
        if not self.cookie_secure:
            invalid.append("cookie_secure")
        if not self.app_origins or any(
            not origin.startswith("https://") for origin in self.app_origins
        ):
            invalid.append("app_origins")
        if self.s3_secret_key == "fablis_dev_storage":
            invalid.append("s3_secret_key")
        if "fablis_dev_app" in self.database_url:
            invalid.append("database_url")
        if self.gpu_enabled:
            invalid.append("development_gpu_relay")
        if invalid:
            raise RuntimeError("Deployment configuration requires: " + ", ".join(invalid))


@lru_cache
def get_settings() -> Settings:
    return Settings()
