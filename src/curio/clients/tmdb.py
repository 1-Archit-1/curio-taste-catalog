"""TMDB client: search, discover, recommendations, and one-call title hydration.

Lookups: title search, `discover`, `recommendations`, `similar`, keyword search
(`search_keywords`), person search (`search_people`), and the official genre lists (`genres`,
cached per process). A 404 on any list lookup gives an empty list. `hydrate` gives None.

Rules (docs/architecture.md & ADR 0002): httpx only, never the database. The key is passed in
by the caller (obtained through `services.keys.get_tmdb_key`) and goes straight into the HTTP
client. It is never logged; see `clients.redaction`.
"""

import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

import httpx

from curio.clients.ratelimit import RateLimiter
from curio.clients.redaction import install_log_redaction

MediaType = Literal["movie", "series"]

# The default for `Settings.tmdb_api_base_url` (`TMDB_API_BASE_URL`), which is what workers use.
DEFAULT_BASE_URL = "https://api.themoviedb.org/3"
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_CAST = 10
MAX_RETRY_AFTER_SECONDS = 30.0
TRANSIENT_RETRY_BASE_SECONDS = 0.5
_TMDB_PATH: dict[MediaType, str] = {"movie": "movie", "series": "tv"}


class TmdbError(Exception):
    """Raised for non-retryable TMDB failures. Messages never contain the key or URL."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class TmdbAuthError(TmdbError):
    """TMDB rejected the key (401)."""


class TmdbRateLimitError(TmdbError):
    """Still rate limited (429) after exhausting retries."""


@dataclass(frozen=True)
class TmdbRef:
    """A title as returned by search, discover, and recommendations."""

    media_type: MediaType
    tmdb_id: int
    name: str | None = None
    year: int | None = None
    # Display and ranking details from list responses. Not part of a ref's identity.
    poster_path: str | None = field(default=None, compare=False)
    popularity: float | None = field(default=None, compare=False)


@dataclass(frozen=True)
class TmdbKeyword:
    """A keyword entry returned by `/search/keyword`."""

    id: int
    name: str


@dataclass(frozen=True)
class TmdbPerson:
    """A person entry returned by `/search/person`."""

    id: int
    name: str
    known_for_department: str | None = None


@dataclass(frozen=True)
class TmdbGenre:
    """A genre entry returned by `/genre/{movie|tv}/list`."""

    id: int
    name: str


_GENRE_CACHE: dict[MediaType, list[TmdbGenre]] = {}


def clear_genre_cache() -> None:
    """Clear the process-level TMDB genre list cache (intended for tests)."""
    _GENRE_CACHE.clear()


@dataclass(frozen=True)
class TmdbTitle:
    """A fully described title. `imdb_id` is None when TMDB has none."""

    media_type: MediaType
    tmdb_id: int
    imdb_id: str | None
    name: str
    year: int | None
    description: str | None
    rating: float | None
    poster_path: str | None
    genres: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    cast: list[str] = field(default_factory=list)
    directors: list[str] = field(default_factory=list)
    genre_ids: list[int] = field(default_factory=list)
    keyword_ids: list[int] = field(default_factory=list)
    vote_count: int | None = None
    popularity: float | None = None
    original_language: str | None = None
    runtime: int | None = None
    release_date: date | None = None
    # TMDB collection (franchise) for movies; series have none.
    collection_id: int | None = None
    collection_name: str | None = None


def _year(date: str | None) -> int | None:
    if date and len(date) >= 4 and date[:4].isdigit():
        return int(date[:4])
    return None


def _release_date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _runtime(media_type: MediaType, data: dict[str, Any]) -> int | None:
    """Minutes. Series use `episode_run_time[0]`, falling back to `last_episode_to_air.runtime`."""
    if media_type == "movie":
        minutes = data.get("runtime")
    else:
        episode_run_time = data.get("episode_run_time")
        minutes = episode_run_time[0] if episode_run_time else None
        if not minutes:
            minutes = (data.get("last_episode_to_air") or {}).get("runtime")
    return minutes or None


def _ref(media_type: MediaType, item: dict[str, Any]) -> TmdbRef:
    date = item.get("release_date") if media_type == "movie" else item.get("first_air_date")
    name = item.get("title") if media_type == "movie" else item.get("name")
    popularity = item.get("popularity")
    return TmdbRef(
        media_type,
        item["id"],
        name,
        _year(date),
        poster_path=item.get("poster_path") or None,
        popularity=float(popularity) if isinstance(popularity, int | float) else None,
    )


class TmdbClient:
    def __init__(
        self,
        api_key: str,
        limiter: RateLimiter,
        *,
        http: httpx.AsyncClient | None = None,
        max_retries: int = 3,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        install_log_redaction()
        self._base_url = base_url.rstrip("/")
        key = api_key.strip()
        self._headers = {"Accept": "application/json"}
        self._params: dict[str, str] = {}
        # v4 Read Access Tokens are JWTs; v3 keys are short hex strings (same rule as providers).
        if len(key) > 64 or "." in key:
            self._headers["Authorization"] = f"Bearer {key}"
        else:
            self._params["api_key"] = key
        self._limiter = limiter
        self._http = http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_SECONDS)
        self._owns_http = http is None
        self._max_retries = max_retries
        self._sleep = sleep

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "TmdbClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """GET with rate limiting and retries for 429, 5xx, and timeouts. Returns None on 404."""
        query = {**(params or {}), **self._params}
        for attempt in range(self._max_retries + 1):
            await self._limiter.acquire()
            try:
                resp = await self._http.get(
                    f"{self._base_url}{path}", params=query, headers=self._headers
                )
            except httpx.TimeoutException:
                if attempt < self._max_retries:
                    await self._sleep(
                        min(TRANSIENT_RETRY_BASE_SECONDS * (2**attempt), MAX_RETRY_AFTER_SECONDS)
                    )
                    continue
                # Omit exception text: it can carry the request URL.
                raise TmdbError("timed out contacting TMDB") from None
            except httpx.HTTPError:
                raise TmdbError("network error contacting TMDB") from None
            if resp.status_code == 429:
                if attempt == self._max_retries:
                    raise TmdbRateLimitError("TMDB rate limit persisted after retries", 429)
                delay = _retry_delay(resp, attempt)
                # Make every other in-flight request wait too, not just this one.
                self._limiter.back_off(delay)
                await self._sleep(delay)
                continue
            if resp.status_code >= 500:
                if attempt < self._max_retries:
                    await self._sleep(
                        min(TRANSIENT_RETRY_BASE_SECONDS * (2**attempt), MAX_RETRY_AFTER_SECONDS)
                    )
                    continue
                raise TmdbError(f"TMDB returned HTTP {resp.status_code}", resp.status_code)
            if resp.status_code == 404:
                return None
            if resp.status_code in (401, 403):
                raise TmdbAuthError(
                    f"TMDB rejected the API key (HTTP {resp.status_code})", resp.status_code
                )
            if resp.status_code >= 400:
                raise TmdbError(f"TMDB returned HTTP {resp.status_code}", resp.status_code)
            try:
                return resp.json()
            except ValueError:
                raise TmdbError("TMDB returned a non-JSON response", resp.status_code) from None
        raise AssertionError("unreachable")  # pragma: no cover

    async def search(
        self, media_type: MediaType, title: str, year: int | None = None
    ) -> list[TmdbRef]:
        params: dict[str, Any] = {"query": title}
        if year is not None:
            params["year" if media_type == "movie" else "first_air_date_year"] = year
        data = await self._get(f"/search/{_TMDB_PATH[media_type]}", params)
        return _refs(media_type, data)

    async def discover(
        self, media_type: MediaType, *, page: int = 1, **filters: Any
    ) -> list[TmdbRef]:
        """`filters` are passed through as TMDB discover query parameters."""
        data = await self._get(f"/discover/{_TMDB_PATH[media_type]}", {**filters, "page": page})
        return _refs(media_type, data)

    async def recommendations(
        self, media_type: MediaType, tmdb_id: int, *, page: int = 1
    ) -> list[TmdbRef]:
        data = await self._get(
            f"/{_TMDB_PATH[media_type]}/{tmdb_id}/recommendations", {"page": page}
        )
        return _refs(media_type, data)

    async def similar(self, media_type: MediaType, tmdb_id: int, *, page: int = 1) -> list[TmdbRef]:
        """Titles TMDB considers similar to `tmdb_id`."""
        data = await self._get(f"/{_TMDB_PATH[media_type]}/{tmdb_id}/similar", {"page": page})
        return _refs(media_type, data)

    async def search_keywords(self, query: str, *, page: int = 1) -> list[TmdbKeyword]:
        """Search TMDB keywords by name."""
        data = await self._get("/search/keyword", {"query": query, "page": page})
        try:
            return [
                TmdbKeyword(id=k["id"], name=k["name"]) for k in (data or {}).get("results", [])
            ]
        except (KeyError, TypeError, AttributeError):
            raise TmdbError("TMDB returned an unexpected response shape") from None

    async def search_people(self, query: str, *, page: int = 1) -> list[TmdbPerson]:
        """Search TMDB people (cast/crew) by name."""
        data = await self._get("/search/person", {"query": query, "page": page})
        try:
            return [
                TmdbPerson(
                    id=p["id"],
                    name=p["name"],
                    known_for_department=p.get("known_for_department") or None,
                )
                for p in (data or {}).get("results", [])
            ]
        except (KeyError, TypeError, AttributeError):
            raise TmdbError("TMDB returned an unexpected response shape") from None

    async def genres(self, media_type: MediaType) -> list[TmdbGenre]:
        """Return TMDB's official genre list for `media_type`, cached in-process."""
        cached = _GENRE_CACHE.get(media_type)
        if cached is not None:
            return list(cached)
        data = await self._get(f"/genre/{_TMDB_PATH[media_type]}/list")
        try:
            parsed = [TmdbGenre(id=g["id"], name=g["name"]) for g in (data or {}).get("genres", [])]
        except (KeyError, TypeError, AttributeError):
            raise TmdbError("TMDB returned an unexpected response shape") from None
        if parsed:
            _GENRE_CACHE[media_type] = parsed
        return list(parsed)

    async def hydrate(self, media_type: MediaType, tmdb_id: int) -> TmdbTitle | None:
        """Details, external IDs, keywords, and credits in one request. None if TMDB 404s."""
        data = await self._get(
            f"/{_TMDB_PATH[media_type]}/{tmdb_id}",
            {"append_to_response": "external_ids,keywords,credits"},
        )
        if data is None:
            return None
        try:
            return _parse_title(media_type, data)
        except (KeyError, TypeError, AttributeError):
            raise TmdbError("TMDB returned an unexpected response shape") from None


def _refs(media_type: MediaType, data: dict[str, Any] | None) -> list[TmdbRef]:
    try:
        return [_ref(media_type, r) for r in (data or {}).get("results", [])]
    except (KeyError, TypeError, AttributeError):
        raise TmdbError("TMDB returned an unexpected response shape") from None


def _retry_delay(resp: httpx.Response, attempt: int) -> float:
    try:
        parsed = float(resp.headers["Retry-After"])
        if math.isfinite(parsed):
            return min(max(0.0, parsed), MAX_RETRY_AFTER_SECONDS)
    except (KeyError, ValueError):
        pass
    return min(float(2**attempt), MAX_RETRY_AFTER_SECONDS)


def _parse_title(media_type: MediaType, data: dict[str, Any]) -> TmdbTitle:
    ref = _ref(media_type, data)
    release = data.get("release_date") if media_type == "movie" else data.get("first_air_date")
    external = data.get("external_ids") or {}
    imdb_id = data.get("imdb_id") or external.get("imdb_id") or None
    kw = data.get("keywords") or {}
    keyword_items = kw.get("keywords" if media_type == "movie" else "results", [])
    credits_ = data.get("credits") or {}
    if media_type == "movie":
        directors = [c["name"] for c in credits_.get("crew", []) if c.get("job") == "Director"]
    else:
        directors = [c["name"] for c in data.get("created_by", [])]
    vote_count = data.get("vote_count")
    rating = data.get("vote_average") if vote_count else None
    collection = data.get("belongs_to_collection") or {}
    return TmdbTitle(
        media_type=media_type,
        tmdb_id=ref.tmdb_id,
        imdb_id=imdb_id,
        name=ref.name or "",
        year=ref.year,
        description=data.get("overview") or None,
        rating=rating,
        poster_path=data.get("poster_path"),
        genres=[g["name"] for g in data.get("genres") or []],
        keywords=[k["name"] for k in keyword_items],
        cast=[c["name"] for c in credits_.get("cast", [])[:MAX_CAST]],
        directors=directors,
        genre_ids=[g["id"] for g in data.get("genres") or []],
        keyword_ids=[k["id"] for k in keyword_items],
        vote_count=vote_count,
        popularity=data.get("popularity"),
        original_language=data.get("original_language"),
        runtime=_runtime(media_type, data),
        release_date=_release_date(release),
        collection_id=collection.get("id"),
        collection_name=collection.get("name"),
    )
