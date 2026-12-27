"""API key management and decrypt audit schemas."""

from datetime import datetime

from pydantic import BaseModel, Field

from curio.clients.providers import KeyType


class ApiKeyRequest(BaseModel):
    api_key: str = Field(min_length=1)


class KeyStatusResponse(BaseModel):
    configured: bool
    last4: str | None = None
    updated_at: datetime | None = None
    paused_reason: str | None = None


class KeyTestResponse(BaseModel):
    ok: bool
    status_code: int | None = None
    detail: str
    # LLM keys: whether the user's model (or the provider default) is available to the key.
    # null when it wasn't checked.
    model_available: bool | None = None


class KeySavedResponse(BaseModel):
    key_type: KeyType
    configured: bool = True
    last4: str
    updated_at: datetime
    # See `KeyTestResponse`. When false, `detail` says which model isn't available.
    model_available: bool | None = None
    detail: str | None = None


class KeyDeletedResponse(BaseModel):
    deleted: bool


class AuditEntryResponse(BaseModel):
    id: int
    key_type: KeyType
    job_id: str | None = None
    reason: str
    created_at: datetime


class AuditLogResponse(BaseModel):
    entries: list[AuditEntryResponse]
