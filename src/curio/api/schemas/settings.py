"""User settings and addon manifest URL schemas."""

from uuid import UUID

from pydantic import BaseModel, Field

from curio.api.schemas.keys import KeyStatusResponse
from curio.clients.providers import KeyType


class UpdateSettingsRequest(BaseModel):
    llm_provider: KeyType
    monthly_token_budget: int | None = Field(default=None, gt=0)
    # The user's own model for `llm_provider`; null or blank uses the server default. Omitted
    # while changing the provider, it is cleared, so one provider's model never reaches another.
    llm_model: str | None = Field(default=None, max_length=200)


class SettingsResponse(BaseModel):
    user_id: UUID
    username: str
    addon_manifest_url: str
    llm_provider: KeyType
    supported_llm_providers: list[KeyType]
    llm_model: str | None = None
    # The server's default model per LLM provider, used when `llm_model` is null.
    llm_default_models: dict[KeyType, str]
    monthly_token_budget: int | None = None
    jobs_paused_reason: str | None = None
    keys: dict[KeyType, KeyStatusResponse]


class RotateAddonTokenResponse(BaseModel):
    addon_manifest_url: str
