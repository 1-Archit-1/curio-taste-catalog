import pytest
from pydantic import ValidationError

from curio.settings import Settings


def test_settings_read_from_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db:5432/curio")
    monkeypatch.setenv("DB_POOL_MAX_SIZE", "3")
    settings = Settings(_env_file=None)
    assert settings.database_url == "postgresql://u:p@db:5432/curio"
    assert settings.db_pool_max_size == 3


def test_embedding_model_defaults_to_the_local_model():
    settings = Settings(_env_file=None, database_url="postgresql://unused")
    assert settings.embedding_model == "embeddinggemma-300m"
    assert settings.embedding_threads == 4


@pytest.mark.parametrize("model", ["gemini-embedding-001", "embeddinggemma-300M", ""])
def test_unregistered_embedding_model_fails_at_startup(model):
    with pytest.raises(ValidationError, match="EMBEDDING_MODEL must be one of"):
        Settings(_env_file=None, database_url="postgresql://unused", embedding_model=model)


def test_embedding_threads_must_be_positive():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="postgresql://unused", embedding_threads=0)


def test_rss_refresh_interval_defaults_to_six_hours_and_must_be_positive():
    assert (
        Settings(_env_file=None, database_url="postgresql://unused").rss_refresh_interval_hours == 6
    )
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="postgresql://unused", rss_refresh_interval_hours=0)


def _simkl_settings(**values: object) -> Settings:
    return Settings(_env_file=None, database_url="postgresql://unused", **values)  # type: ignore[arg-type]


def test_simkl_is_not_configured_without_credentials_or_redirect_uri():
    assert not _simkl_settings().simkl_oauth_configured
    assert not _simkl_settings(simkl_client_id="id", simkl_client_secret="s").simkl_oauth_configured
    assert not _simkl_settings(
        simkl_client_secret="s", public_base_url="https://curio.example"
    ).simkl_oauth_configured
    assert not _simkl_settings(
        simkl_client_id="id", public_base_url="https://curio.example"
    ).simkl_oauth_configured


def test_simkl_redirect_uri_derives_from_public_base_url():
    settings = _simkl_settings(
        simkl_client_id="id", simkl_client_secret="s", public_base_url="https://curio.example/"
    )
    assert settings.simkl_oauth_configured
    assert settings.simkl_effective_redirect_uri == "https://curio.example/api/simkl/callback"


def test_simkl_redirect_uri_setting_wins_over_public_base_url():
    settings = _simkl_settings(
        simkl_client_id="id",
        simkl_client_secret="s",
        simkl_redirect_uri="http://localhost:8000/api/simkl/callback",
        public_base_url="https://curio.example",
    )
    assert settings.simkl_effective_redirect_uri == "http://localhost:8000/api/simkl/callback"


def test_simkl_blank_values_from_compose_count_as_unset(monkeypatch):
    for name in ("SIMKL_CLIENT_ID", "SIMKL_CLIENT_SECRET", "SIMKL_REDIRECT_URI", "PUBLIC_BASE_URL"):
        monkeypatch.setenv(name, "")
    settings = _simkl_settings()
    assert settings.simkl_client_id is None
    assert settings.simkl_client_secret is None
    assert settings.simkl_effective_redirect_uri is None
    assert not settings.simkl_oauth_configured


@pytest.mark.parametrize(
    "uri",
    [
        "curio.example/api/simkl/callback",
        "javascript:alert(1)",
        "https://curio.example/cb?x=1",
        "https://curio.example/cb#frag",
    ],
)
def test_simkl_redirect_uri_must_be_a_plain_absolute_http_url(uri):
    with pytest.raises(ValidationError):
        _simkl_settings(simkl_redirect_uri=uri)


def test_simkl_client_secret_is_not_in_repr():
    settings = _simkl_settings(simkl_client_secret="very-secret-value")
    assert "very-secret-value" not in repr(settings)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tmdb_cache_max_age_days", 0),
        ("tmdb_cache_max_age_days", -1),
        ("tmdb_max_pages", 0),
        ("tmdb_max_pages", 501),
    ],
)
def test_tmdb_cache_settings_reject_out_of_range_values(field, value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="postgresql://unused", **{field: value})


def test_tmdb_cache_settings_bounds_are_accepted():
    settings = Settings(
        _env_file=None,
        database_url="postgresql://unused",
        tmdb_cache_max_age_days=1,
        tmdb_max_pages=500,
    )
    assert (settings.tmdb_cache_max_age_days, settings.tmdb_max_pages) == (1, 500)


def test_blank_llm_settings_fall_back_to_the_defaults(monkeypatch):
    # docker-compose passes unset variables as empty strings.
    for name in ("LLM_DEFAULT_MODEL_GEMINI", "OPENROUTER_API_BASE_URL", "COMPILE_COOLDOWN_SECONDS"):
        monkeypatch.setenv(name, "")
    settings = Settings(_env_file=None, database_url="postgresql://x@localhost/x")
    assert settings.llm_default_model("gemini") == "gemini-3.5-flash-lite"
    assert settings.openrouter_api_base_url == "https://openrouter.ai/api/v1"
    assert settings.compile_cooldown_seconds == 60


def test_provider_urls_are_configurable_and_must_be_https(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_BASE_URL", "https://gateway.example/openrouter/v1/")
    settings = Settings(_env_file=None, database_url="postgresql://x@localhost/x")
    assert settings.openrouter_api_base_url == "https://gateway.example/openrouter/v1"
    monkeypatch.setenv("OPENROUTER_API_BASE_URL", "http://openrouter.ai/api/v1")
    with pytest.raises(ValueError):
        Settings(_env_file=None, database_url="postgresql://x@localhost/x")


def test_scorer_settings_default_and_blank_compose_values_use_the_defaults(monkeypatch):
    from curio.services.scoring import ScoringConfig

    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("DIVERSITY_MAX_PER_COLLECTION", "")
    monkeypatch.setenv("SCORER_RATING_PRIOR_VOTES_SERIES", " ")
    monkeypatch.setenv("SCORER_TASTE_NEIGHBOURS", "5")
    config = ScoringConfig.from_settings(Settings(_env_file=None))
    assert config.max_per_collection == 2
    assert config.rating_prior_votes == {"movie": 200, "series": 100}
    assert config.taste_neighbours == 5
    # The settings defaults and the dataclass defaults agree.
    monkeypatch.delenv("SCORER_TASTE_NEIGHBOURS")
    assert ScoringConfig.from_settings(Settings(_env_file=None)) == ScoringConfig()


@pytest.mark.parametrize(
    "values",
    [
        {"diversity_mmr_lambda": 1.5},
        {"diversity_max_per_director": 0},
        {"scorer_taste_neighbours": 0},
    ],
)
def test_scorer_settings_reject_out_of_range_values(values):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="postgresql://unused", **values)
