from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from curio.clients.tmdb import DEFAULT_BASE_URL as TMDB_DEFAULT_BASE_URL

SIMKL_CALLBACK_PATH = "/api/simkl/callback"

# Settings that compose may pass as empty strings, meaning "use the default".
_BLANK_MEANS_DEFAULT = frozenset(
    {
        "llm_default_model_gemini",
        "llm_default_model_openai",
        "llm_default_model_anthropic",
        "llm_default_model_openrouter",
        "gemini_api_base_url",
        "openai_api_base_url",
        "anthropic_api_base_url",
        "openrouter_api_base_url",
        "llm_timeout_seconds",
        "tmdb_api_base_url",
        "compile_cooldown_seconds",
        "scorer_taste_neighbours",
        "scorer_recency_half_life_days",
        "scorer_recency_floor",
        "scorer_anti_taste_factor",
        "scorer_soft_preference_share",
        "scorer_rating_prior_mean_movie",
        "scorer_rating_prior_mean_series",
        "scorer_rating_prior_votes_movie",
        "scorer_rating_prior_votes_series",
        "diversity_mmr_lambda",
        "diversity_max_per_collection",
        "diversity_max_per_director",
        "baseline_pool_target",
        "baseline_favourites_limit",
        "baseline_disliked_limit",
        "baseline_taste_rec_seeds",
        "baseline_inspiration_min_rating",
        "low_pool_ratio",
        "exhausted_min_new_titles",
        "exhausted_backoff_hours",
        "exhausted_backoff_max_hours",
    }
)


class Settings(BaseSettings):
    """Process configuration, read from environment variables (and `.env` if present)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    db_pool_max_size: int = 10
    db_pool_timeout_seconds: float = 5.0
    worker_heartbeat_seconds: float = 30.0
    log_level: str = "INFO"
    # Job queue (#25). A running job holds a lease that its worker renews every lease/3 seconds;
    # another worker reclaims the job once the lease has expired.
    job_lease_seconds: int = Field(default=120, ge=10)
    # Public Letterboxd diary RSS sources are polled by the worker at most this often (#5).
    rss_refresh_interval_hours: int = Field(default=6, ge=1)

    # SSE job streams (#25). Limits are per API process.
    sse_max_streams_per_user: int = Field(default=5, ge=1)
    sse_max_stream_seconds: float = Field(default=1800.0, gt=0)
    # Upper bound for the best-effort served-titles write after an addon catalog response.
    served_titles_timeout_seconds: float = Field(default=2.0, gt=0)

    # TMDB rate limiting (#4). The limit is per process: the total request budget divided by
    # the number of worker processes (TMDB asks for roughly 40-50 requests/second per IP).
    tmdb_requests_per_second_total: float = 40.0
    worker_process_count: int = 1
    # TMDB API base URL, for key tests and every TMDB request. Change it if TMDB moves the API, or
    # to route through a proxy.
    tmdb_api_base_url: str = TMDB_DEFAULT_BASE_URL
    tmdb_poster_base_url: str = "https://image.tmdb.org/t/p/w500"
    tmdb_max_pages: int = Field(
        default=5,
        ge=1,
        le=500,
        description="Most TMDB list pages one page-walking lookup reads. TMDB serves at most 500.",
    )
    tmdb_cache_max_age_days: int = Field(
        default=7,
        ge=1,
        description=(
            "Days before a cached title is refreshed from TMDB the next time it is requested. "
            "Must be at least 1: 0 would refresh every title on every request."
        ),
    )

    # Embeddings (ADR 0011, #41): a local ONNX model run in the worker. Must be a key of
    # `curio.clients.embeddings.MODELS`. The stored column is vector(768); changing the dimension
    # needs a migration, and changing the model re-embeds the cache lazily.
    embedding_model: str = "embeddinggemma-300m"
    # Where model files are downloaded on first use. Shared by every worker on a host (compose
    # mounts a volume here); downloads are serialized with a file lock.
    embedding_cache_dir: Path = Field(
        default_factory=lambda: Path.home() / ".cache" / "curio" / "models"
    )
    # ONNX Runtime intra-op threads per process that embeds.
    embedding_threads: int = Field(default=4, ge=1)

    # LLM providers (#23). The model a user's compile uses is their `users.llm_model`, or else the
    # default for their provider below.
    llm_default_model_gemini: str = "gemini-3.5-flash-lite"
    llm_default_model_openai: str = "gpt-6-luna"
    llm_default_model_anthropic: str = "claude-haiku-5-5"
    llm_default_model_openrouter: str = "google/gemini-3.5-flash-lite"
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    # Provider API base URLs, used both to test keys and to call the models. Change them here if a
    # provider moves an endpoint, or to point at a proxy or gateway.
    gemini_api_base_url: str = "https://generativelanguage.googleapis.com"
    openai_api_base_url: str = "https://api.openai.com/v1"
    anthropic_api_base_url: str = "https://api.anthropic.com"
    openrouter_api_base_url: str = "https://openrouter.ai/api/v1"
    # Recipes (#23, ADR 0008 §2). A new compile of a preset starts at least this long after the
    # previous one was queued.
    compile_cooldown_seconds: int = Field(default=60, ge=0)
    # The shared scorer and diversity pass (#7, `services/scoring.py`). Starting values; #11 tunes
    # them. Per-prompt-type weights and pool shares are tables in `curio/recipes.py` instead.
    # Taste: each title is compared with this many of the user's nearest favourites (and nearest
    # anti-taste titles).
    scorer_taste_neighbours: int = Field(default=3, ge=1, le=50)
    # A favourite's weight halves every this many days since it was watched, down to the floor.
    scorer_recency_half_life_days: float = Field(default=730.0, gt=0)
    scorer_recency_floor: float = Field(default=0.3, ge=0, le=1)
    # How strongly closeness to anti-taste titles subtracts from closeness to favourites.
    scorer_anti_taste_factor: float = Field(default=0.5, ge=0)
    # Weight of the soft-preference share inside prompt match (mood text and seeds count 1 each).
    scorer_soft_preference_share: float = Field(default=0.25, ge=0)
    # Bayesian rating: the prior mean C (0-10) and vote threshold m per media type.
    scorer_rating_prior_mean_movie: float = Field(default=6.5, ge=0, le=10)
    scorer_rating_prior_mean_series: float = Field(default=6.5, ge=0, le=10)
    scorer_rating_prior_votes_movie: int = Field(default=200, ge=0)
    scorer_rating_prior_votes_series: int = Field(default=100, ge=0)
    # Diversity: MMR λ (1 = score only, 0 = variety only) and caps per collection and director.
    diversity_mmr_lambda: float = Field(default=0.7, ge=0, le=1)
    diversity_max_per_collection: int = Field(default=2, ge=1)
    diversity_max_per_director: int = Field(default=3, ge=1)
    # The baseline pipeline (#7, `services/baseline.py`).
    # Titles gathered before scoring, split across pool sources by the recipe's pool shares.
    baseline_pool_target: int = Field(default=200, ge=10, le=2000)
    # Taste uses at most this many of the user's best liked titles, and anti-taste at most this
    # many disliked titles. Titles beyond them are skipped.
    baseline_favourites_limit: int = Field(default=300, ge=1)
    baseline_disliked_limit: int = Field(default=100, ge=0)
    # Favourites whose TMDB recommendations form the `taste_recs` pool source.
    baseline_taste_rec_seeds: int = Field(default=5, ge=1, le=50)
    # Inspiration sources add titles they rated at least this (0-10) to the pool.
    baseline_inspiration_min_rating: float = Field(default=8.0, ge=0, le=10)
    # Pool depletion (#7, #54). A preset in a catalog slot is low when its remaining titles are
    # fewer than this share of the titles its last run saved (an empty preset is always low). Low
    # presets refill automatically (trigger `low_pool`) after a sync, an import, an RSS poll or a
    # veto. 0.5: a preset of 50 refills under 25, one of 10 under 5.
    low_pool_ratio: float = Field(default=0.5, ge=0, le=1)
    # A run that adds fewer titles than this that weren't in the preset before marks the preset
    # exhausted ("Out of new titles"). Its automatic refills then wait `exhausted_backoff_hours`,
    # doubling with each such run in a row, up to `exhausted_backoff_max_hours`. The default 1 means
    # only a run that finds nothing new counts.
    exhausted_min_new_titles: int = Field(default=1, ge=0, le=50)
    exhausted_backoff_hours: float = Field(default=24.0, gt=0)
    exhausted_backoff_max_hours: float = Field(default=720.0, gt=0)

    # Process-split sealed-box keypair (ADR 0002):
    # - API processes receive only KEY_PUBLIC_KEY (can encrypt, never decrypt).
    # - Worker processes receive KEY_PRIVATE_KEY (can decrypt).
    key_public_key: str | None = None
    key_private_key: str | None = None

    # Control-plane sessions & public addon URL
    session_cookie_name: str = "curio_session"
    session_ttl_days: int = 30
    session_cookie_secure: bool = False
    public_base_url: str | None = None
    frontend_dist_dir: str | None = None

    # Simkl (#6): register a "Server apps & services" app (AUTH V2) at simkl.com/settings/developer.
    # The redirect URI is never taken from a request. It is SIMKL_REDIRECT_URI, or
    # PUBLIC_BASE_URL + /api/simkl/callback. The API and the worker both need the client secret
    # (the worker refreshes and revokes tokens).
    simkl_client_id: str | None = None
    simkl_client_secret: SecretStr | None = None
    simkl_redirect_uri: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _blank_llm_settings_use_defaults(cls, data: object) -> object:
        # docker-compose passes unset variables as empty strings; the defaults above apply.
        if isinstance(data, dict):
            return {
                k: v
                for k, v in data.items()
                if not (k in _BLANK_MEANS_DEFAULT and isinstance(v, str) and not v.strip())
            }
        return data

    @field_validator("embedding_model")
    @classmethod
    def _embedding_model_is_registered(cls, value: str) -> str:
        from curio.clients.embeddings import MODELS

        if value not in MODELS:
            raise ValueError(f"EMBEDDING_MODEL must be one of {sorted(MODELS)}, got {value!r}")
        return value

    @field_validator("simkl_client_id", "simkl_client_secret", "simkl_redirect_uri", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        # docker-compose passes unset variables through as empty strings.
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("simkl_redirect_uri")
    @classmethod
    def _redirect_uri_is_absolute_http(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError("SIMKL_REDIRECT_URI must be an absolute http(s) URL")
        if parts.query or parts.fragment:
            # Simkl compares the URI as a plain string and rejects a query or fragment.
            raise ValueError("SIMKL_REDIRECT_URI must not have a query string or fragment")
        return value

    @property
    def simkl_effective_redirect_uri(self) -> str | None:
        """The `redirect_uri` sent to Simkl's authorize and token endpoints, or `None`."""
        if self.simkl_redirect_uri:
            return self.simkl_redirect_uri
        if self.public_base_url and self.public_base_url.strip():
            return self.public_base_url.strip().rstrip("/") + SIMKL_CALLBACK_PATH
        return None

    @property
    def simkl_oauth_configured(self) -> bool:
        return bool(
            self.simkl_client_id
            and self.simkl_client_secret
            and self.simkl_client_secret.get_secret_value()
            and self.simkl_effective_redirect_uri
        )

    @field_validator(
        "tmdb_api_base_url",
        "gemini_api_base_url",
        "openai_api_base_url",
        "anthropic_api_base_url",
        "openrouter_api_base_url",
    )
    @classmethod
    def _base_url_is_https(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.netloc:
            # Keys travel in headers to these URLs, so they must be HTTPS.
            raise ValueError("TMDB and LLM API base URLs must be absolute https:// URLs")
        return value.rstrip("/")

    def llm_default_model(self, provider: str) -> str:
        """The server's default model for an LLM provider (`gemini`, `openai`, ...)."""
        return {
            "gemini": self.llm_default_model_gemini,
            "openai": self.llm_default_model_openai,
            "anthropic": self.llm_default_model_anthropic,
            "openrouter": self.llm_default_model_openrouter,
        }[provider]

    @property
    def tmdb_requests_per_second_per_process(self) -> float:
        return self.tmdb_requests_per_second_total / max(1, self.worker_process_count)
