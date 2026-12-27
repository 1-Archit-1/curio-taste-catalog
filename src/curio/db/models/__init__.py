"""SQLAlchemy 2.0 declarative models — the single source of truth for the schema."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


from curio.db.models.catalogs import (  # noqa: E402
    CatalogPreset,
    CatalogSlot,
    MediaItem,
    PresetTitle,
    ServedTitle,
    Veto,
    WatchHistory,
)
from curio.db.models.jobs import Job, Run, RunEvent  # noqa: E402
from curio.db.models.keys import KeyDecryptAudit, UserApiKey  # noqa: E402
from curio.db.models.llm import LlmUsage  # noqa: E402
from curio.db.models.simkl import (  # noqa: E402
    SimklConnection,
    SimklOAuthState,
    SimklRevocation,
)
from curio.db.models.sources import (  # noqa: E402
    ImportIssue,
    Source,
    SourceItem,
    SourceUpload,
    UserSource,
    UserSourcePriority,
)
from curio.db.models.users import LoginToken, Session, User  # noqa: E402

__all__ = [
    "Base",
    "PresetTitle",
    "ImportIssue",
    "Job",
    "KeyDecryptAudit",
    "LlmUsage",
    "LoginToken",
    "MediaItem",
    "CatalogPreset",
    "Run",
    "RunEvent",
    "ServedTitle",
    "Session",
    "SimklConnection",
    "SimklOAuthState",
    "SimklRevocation",
    "CatalogSlot",
    "Source",
    "SourceItem",
    "SourceUpload",
    "User",
    "UserApiKey",
    "UserSource",
    "UserSourcePriority",
    "Veto",
    "WatchHistory",
]
