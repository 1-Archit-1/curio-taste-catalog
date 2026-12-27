"""Per-user API key management, worker key-access with audit logging, and rotation.

Follows ADR 0002:
- API processes encrypt with KEY_PUBLIC_KEY only; plaintext is tested, encrypted, and discarded.
- Workers decrypt just-in-time via `get_llm_key` / `get_tmdb_key` (backed by `get_user_api_key`),
  recording an audit row on every decryption. The audit row is committed in its own session
  from `audit_session_factory`, before the plaintext is returned, so it survives a rollback of
  the caller's job transaction.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio.clients.providers import (
    LLM_PROVIDERS,
    KeyType,
    KeyValidationResult,
    ProviderEndpoints,
    validate_provider_key,
)
from curio.crypto import KeyDecryptor, KeyEncryptor, mask_last4
from curio.db.models.keys import KeyDecryptAudit
from curio.repositories import catalogs as catalogs_repo
from curio.repositories import jobs as jobs_repo
from curio.repositories import keys as keys_repo
from curio.repositories import simkl as simkl_repo
from curio.repositories import sources as sources_repo
from curio.repositories import users as users_repo
from curio.repositories.keys import ApiKeyMetadataRow
from curio.settings import Settings


class KeyValidationFailedError(ValueError):
    """Raised when a submitted API key fails provider validation before storage."""


class KeyNotFoundError(LookupError):
    """Raised when a worker requests a key that the user has not configured."""

    def __init__(self, message: str, key_type: KeyType | None = None) -> None:
        super().__init__(message)
        self.key_type = key_type


@dataclass(frozen=True)
class ResolvedLlmKey:
    provider: KeyType
    api_key: str


def provider_endpoints(settings: Settings | None = None) -> ProviderEndpoints:
    """TMDB and LLM provider base URLs from `settings`, or the `Settings` defaults."""
    if settings is None:
        fields = Settings.model_fields
        return ProviderEndpoints(
            tmdb=fields["tmdb_api_base_url"].default,
            gemini=fields["gemini_api_base_url"].default,
            openai=fields["openai_api_base_url"].default,
            anthropic=fields["anthropic_api_base_url"].default,
            openrouter=fields["openrouter_api_base_url"].default,
        )
    return ProviderEndpoints(
        tmdb=settings.tmdb_api_base_url,
        gemini=settings.gemini_api_base_url,
        openai=settings.openai_api_base_url,
        anthropic=settings.anthropic_api_base_url,
        openrouter=settings.openrouter_api_base_url,
    )


@dataclass(frozen=True)
class SavedApiKey:
    row: ApiKeyMetadataRow
    validation: KeyValidationResult


async def test_api_key(
    key_type: KeyType,
    api_key: str,
    *,
    endpoints: ProviderEndpoints | None = None,
    model: str | None = None,
) -> KeyValidationResult:
    """Validate an API key against its provider without storing it. For an LLM key, `model` is
    checked too (`KeyValidationResult.model_available`)."""
    return await validate_provider_key(
        key_type, api_key, endpoints=endpoints or provider_endpoints(), model=model
    )


async def set_user_api_key(
    session: AsyncSession,
    *,
    user_id: UUID,
    key_type: KeyType,
    api_key: str,
    public_key: str | None,
    endpoints: ProviderEndpoints | None = None,
    model: str | None = None,
) -> SavedApiKey:
    """Test an API key against the provider, then encrypt and store it.

    A model that isn't available to an otherwise valid LLM key doesn't stop the save; the result
    says so, so the user can pick another model.
    """
    encryptor = KeyEncryptor(public_key or "")

    validation = await test_api_key(key_type, api_key, endpoints=endpoints, model=model)
    if not validation.ok:
        raise KeyValidationFailedError(validation.detail)

    cleaned = api_key.strip()
    ciphertext = encryptor.encrypt(cleaned)
    last4 = mask_last4(cleaned)

    row = await keys_repo.upsert_api_key(
        session,
        user_id=user_id,
        key_type=key_type.value,
        encrypted_key=ciphertext,
        last4=last4,
    )
    await resume_key_and_jobs(session, user_id=user_id, key_type=key_type)
    return SavedApiKey(row=row, validation=validation)


async def list_user_key_metadata(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> dict[KeyType, ApiKeyMetadataRow]:
    rows = await keys_repo.list_api_key_metadata(session, user_id=user_id)
    return {KeyType(row.key_type): row for row in rows}


def format_jobs_paused_reason(metadata: Mapping[KeyType, ApiKeyMetadataRow]) -> str | None:
    """Derive a user-facing summary of paused API keys from `user_api_keys` metadata."""
    parts = [
        f"{kt.value}: {row.paused_reason}"
        for kt, row in sorted(metadata.items(), key=lambda item: item[0].value)
        if row.paused_reason
    ]
    return "; ".join(parts) if parts else None


async def delete_user_api_key(
    session: AsyncSession,
    *,
    user_id: UUID,
    key_type: KeyType,
) -> bool:
    deleted = await keys_repo.delete_api_key(session, user_id=user_id, key_type=key_type.value)
    if deleted:
        cancelled = await jobs_repo.cancel_paused_jobs_for_key(
            session, user_id=user_id, key_type=key_type.value
        )
        for job in cancelled:
            if job.job_kind == "lb_import":
                try:
                    upload_id = UUID(str((job.payload or {})["upload_id"]))
                except (KeyError, ValueError, TypeError):
                    pass
                else:
                    await sources_repo.delete_upload(session, user_id=user_id, upload_id=upload_id)
            if job.job_kind == "compile" and job.preset_id is not None:
                await catalogs_repo.fail_compiling_recipe(
                    session,
                    user_id=user_id,
                    preset_id=job.preset_id,
                    error=f"Compile cancelled: the {key_type.value} key was removed.",
                )
            await jobs_repo.notify_job_event(
                session, job_id=job.id, event_id=None, status="cancelled"
            )
    return deleted


async def get_user_api_key(
    session: AsyncSession,
    *,
    audit_session_factory: async_sessionmaker[AsyncSession],
    user_id: UUID,
    key_type: KeyType,
    job_id: str | None,
    reason: str,
    private_key: str | None,
) -> str:
    """Single worker key-access function: decrypts just-in-time and writes an audit row.

    The key is read on `session`, but the audit row is committed in its own session from
    `audit_session_factory`, so a later rollback of `session` cannot erase the record of the
    decryption. If the audit write fails the error propagates and the plaintext is not returned.
    """
    decryptor = KeyDecryptor(private_key)
    row = await keys_repo.get_encrypted_api_key(
        session,
        user_id=user_id,
        key_type=key_type.value,
    )
    if row is None:
        raise KeyNotFoundError(
            f"No {key_type.value} API key configured.",
            key_type=key_type,
        )

    plaintext = decryptor.decrypt(row.encrypted_key)
    async with audit_session_factory() as audit_session:
        await keys_repo.insert_decrypt_audit(
            audit_session,
            user_id=user_id,
            key_type=key_type.value,
            job_id=job_id,
            reason=reason,
        )
        await audit_session.commit()
    return plaintext


async def get_tmdb_key(
    session: AsyncSession,
    *,
    audit_session_factory: async_sessionmaker[AsyncSession],
    user_id: UUID,
    job_id: str | None,
    reason: str,
    private_key: str | None,
) -> str:
    """Decrypt the user's TMDB key for a worker job and log the access."""
    return await get_user_api_key(
        session,
        audit_session_factory=audit_session_factory,
        user_id=user_id,
        key_type=KeyType.TMDB,
        job_id=job_id,
        reason=reason,
        private_key=private_key,
    )


async def get_llm_key(
    session: AsyncSession,
    *,
    audit_session_factory: async_sessionmaker[AsyncSession],
    user_id: UUID,
    job_id: str | None,
    reason: str,
    private_key: str | None,
    provider: KeyType | None = None,
) -> ResolvedLlmKey:
    """Decrypt the user's active (or requested) LLM provider key for a worker job."""
    if provider is None:
        user = await users_repo.get_user_by_id(session, user_id=user_id)
        if user is None:
            raise KeyNotFoundError("User account not found.")
        provider = KeyType(user.llm_provider)
    elif provider not in LLM_PROVIDERS:
        raise ValueError(f"'{provider.value}' is not an LLM provider")

    plaintext = await get_user_api_key(
        session,
        audit_session_factory=audit_session_factory,
        user_id=user_id,
        key_type=provider,
        job_id=job_id,
        reason=reason,
        private_key=private_key,
    )
    return ResolvedLlmKey(provider=provider, api_key=plaintext)


async def decrypt_simkl_secrets(
    audit_session_factory: async_sessionmaker[AsyncSession],
    *,
    user_id: UUID,
    job_id: str | None,
    reason: str,
    private_key: str | None,
    ciphertexts: Sequence[bytes],
) -> list[str]:
    """Worker key access for Simkl tokens: decrypts sealed tokens and writes one audit row.

    The ciphertexts come from `simkl_connections` or `simkl_revocations`. Like
    `get_user_api_key`, the audit row is committed on its own session before any plaintext is
    returned, so a later rollback can't erase the record.
    """
    decryptor = KeyDecryptor(private_key)
    plaintexts = [decryptor.decrypt(ciphertext) for ciphertext in ciphertexts]
    async with audit_session_factory() as audit_session:
        await keys_repo.insert_decrypt_audit(
            audit_session,
            user_id=user_id,
            key_type=KeyType.SIMKL.value,
            job_id=job_id,
            reason=reason,
        )
        await audit_session.commit()
    return plaintexts


def seal_in_worker(private_key: str | None, plaintext: str) -> bytes:
    """Seal a refreshed token. Workers hold only the private key, which implies the public one."""
    return KeyEncryptor(KeyDecryptor(private_key).public_key_b64).encrypt(plaintext)


async def list_user_audit_entries(
    session: AsyncSession,
    *,
    user_id: UUID,
    limit: int = 50,
) -> list[KeyDecryptAudit]:
    return await keys_repo.list_decrypt_audit(session, user_id=user_id, limit=limit)


async def rotate_all_keys(
    session: AsyncSession,
    *,
    old_private_key: str,
    new_public_key: str,
) -> int:
    """Re-encrypt every stored API key and Simkl token under a new public key, in one transaction.

    Each decryption is audited (reason `rotation`, no job) in the same transaction, so the audit
    rows commit or roll back together with the re-encryption.
    """
    decryptor = KeyDecryptor(old_private_key)
    encryptor = KeyEncryptor(new_public_key)

    async with session.begin_nested():
        rows = await keys_repo.lock_all_encrypted_keys(session)
        for row in rows:
            plaintext = decryptor.decrypt(row.encrypted_key)
            new_ciphertext = encryptor.encrypt(plaintext)
            await keys_repo.update_encrypted_key(
                session,
                user_id=row.user_id,
                key_type=row.key_type,
                encrypted_key=new_ciphertext,
            )
            await keys_repo.insert_decrypt_audit(
                session,
                user_id=row.user_id,
                key_type=row.key_type,
                job_id=None,
                reason="rotation",
            )
        rotated = len(rows)
        # Simkl tokens are sealed under the same keypair, so a rotation has to cover them.
        for connection in await simkl_repo.lock_all_connections(session):
            connection.access_token_ciphertext = encryptor.encrypt(
                decryptor.decrypt(connection.access_token_ciphertext)
            )
            connection.refresh_token_ciphertext = encryptor.encrypt(
                decryptor.decrypt(connection.refresh_token_ciphertext)
            )
            await keys_repo.insert_decrypt_audit(
                session,
                user_id=connection.user_id,
                key_type=KeyType.SIMKL.value,
                job_id=None,
                reason="rotation",
            )
            rotated += 1
        for revocation in await simkl_repo.lock_all_revocations(session):
            revocation.refresh_token_ciphertext = encryptor.encrypt(
                decryptor.decrypt(revocation.refresh_token_ciphertext)
            )
            await keys_repo.insert_decrypt_audit(
                session,
                user_id=revocation.user_id,
                key_type=KeyType.SIMKL.value,
                job_id=None,
                reason="rotation",
            )
            rotated += 1
    return rotated


async def pause_key_and_jobs(
    session: AsyncSession,
    *,
    user_id: UUID,
    key_type: KeyType,
    reason: str,
) -> list[UUID]:
    """Pause `key_type` for `user_id` and pause its queued jobs.

    Jobs already `running` are not touched here; each pauses itself when it hits the key error.

    Simkl has no `user_api_keys` row: `simkl_sync.record_job_failure` owns setting
    `simkl_connections.needs_reconnect`, so for `KeyType.SIMKL` this only pauses queued Simkl jobs.
    """
    if key_type is not KeyType.SIMKL:
        await keys_repo.set_key_paused(
            session,
            user_id=user_id,
            key_type=key_type.value,
            reason=reason,
        )
    paused_ids = await jobs_repo.pause_user_jobs_for_key(
        session,
        user_id=user_id,
        key_type=key_type.value,
        reason=reason,
    )
    for job_id in paused_ids:
        await jobs_repo.notify_job_event(session, job_id=job_id, event_id=None, status="paused")
    return paused_ids


async def resume_key_and_jobs(
    session: AsyncSession,
    *,
    user_id: UUID,
    key_type: KeyType,
) -> list[UUID]:
    """Clear pause on `key_type` and requeue jobs paused on it.

    A new Simkl grant clears `needs_reconnect` itself when it is stored, so for Simkl this only
    requeues the paused jobs.
    """
    if key_type is KeyType.SIMKL:
        return await jobs_repo.resume_user_jobs_for_key(
            session, user_id=user_id, key_type=key_type.value
        )
    await keys_repo.set_key_paused(
        session,
        user_id=user_id,
        key_type=key_type.value,
        reason=None,
    )
    return await jobs_repo.resume_user_jobs_for_key(
        session,
        user_id=user_id,
        key_type=key_type.value,
    )
