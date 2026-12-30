"""User persistence using SQLAlchemy 2.0."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from curio.db.models.users import User


async def create_user(
    session: AsyncSession,
    *,
    username: str,
    addon_token: str,
) -> User:
    stmt = insert(User).values(username=username, addon_token=addon_token).returning(User)
    result = await session.execute(stmt)
    return result.scalar_one()


async def get_user_by_id(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> User | None:
    stmt = select(User).where(User.id == user_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_user_by_username(
    session: AsyncSession,
    *,
    username: str,
) -> User | None:
    stmt = select(User).where(User.username == username)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_user_by_addon_token(
    session: AsyncSession,
    *,
    addon_token: str,
) -> User | None:
    stmt = select(User).where(User.addon_token == addon_token)
    return (await session.execute(stmt)).scalar_one_or_none()


async def update_addon_token(
    session: AsyncSession,
    *,
    user_id: UUID,
    new_addon_token: str,
) -> User | None:
    stmt = (
        update(User)
        .where(User.id == user_id)
        .values(addon_token=new_addon_token, updated_at=func.now())
        .returning(User)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def update_user_settings(
    session: AsyncSession,
    *,
    user_id: UUID,
    llm_provider: str,
    llm_model: str | None,
    monthly_token_budget: int | None,
) -> User | None:
    stmt = (
        update(User)
        .where(User.id == user_id)
        .values(
            llm_provider=llm_provider,
            llm_model=llm_model,
            monthly_token_budget=monthly_token_budget,
            updated_at=func.now(),
        )
        .returning(User)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def touch_last_active(
    session: AsyncSession,
    *,
    user_id: UUID,
    stale_before: datetime,
) -> bool:
    """Set `last_active_at` to now unless it is already newer than `stale_before`. Returns whether
    it was written. Matching no row takes no lock, so most calls cost one index lookup."""
    stmt = (
        update(User)
        .where(
            User.id == user_id,
            or_(User.last_active_at.is_(None), User.last_active_at < stale_before),
        )
        .values(last_active_at=func.now())
        .returning(User.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None
