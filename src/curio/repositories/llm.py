"""LLM token usage persistence."""

from uuid import UUID

from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from curio.db.models.llm import LlmUsage


async def record_usage(
    session: AsyncSession,
    *,
    user_id: UUID,
    run_id: UUID | None,
    job_kind: str,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> None:
    await session.execute(
        insert(LlmUsage).values(
            user_id=user_id,
            run_id=run_id,
            job_kind=job_kind,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
    )


async def tokens_this_month(session: AsyncSession, *, user_id: UUID) -> int:
    """Tokens the user has spent since the start of the current calendar month (UTC)."""
    month_start = text("date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'")
    stmt = select(func.coalesce(func.sum(LlmUsage.input_tokens + LlmUsage.output_tokens), 0)).where(
        LlmUsage.user_id == user_id, LlmUsage.created_at >= month_start
    )
    return int((await session.execute(stmt)).scalar_one())
