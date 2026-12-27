"""Helpers for the recipe compile tests: a fake LLM, recorded TMDB lookups, and stored keys."""

import inspect
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx
from langchain_core.messages import AIMessage, BaseMessage
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio.clients import llm as llm_client
from curio.clients.providers import KeyType
from curio.crypto import KeyEncryptor
from curio.repositories import keys as keys_repo

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "tmdb"
TMDB = "https://api.themoviedb.org/3"

# Search requests the compile tests make, and the recorded response each one returns
# (`scripts/record_tmdb_fixtures.py`). Any other search returns TMDB's empty result.
SEARCH_FIXTURES: dict[tuple[str, str], str] = {
    ("/search/movie", "bodies bodies bodies"): "search_movie_bodies.json",
    ("/search/movie", "drive"): "search_movie_drive.json",
    ("/search/keyword", "christmas"): "search_keyword_christmas.json",
    ("/search/keyword", "road trip"): "search_keyword_road_trip.json",
    ("/search/person", "denis villeneuve"): "search_person_villeneuve.json",
}
EMPTY_SEARCH = {"page": 1, "results": [], "total_pages": 0, "total_results": 0}


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def mock_tmdb(respx_mock: respx.MockRouter) -> list[httpx.Request]:
    """Serve genre lists and the recorded searches. Returns the TMDB requests made."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path.removeprefix("/3")
        if path == "/genre/movie/list":
            return httpx.Response(200, json=fixture("genres_movie.json"))
        if path == "/genre/tv/list":
            return httpx.Response(200, json=fixture("genres_tv.json"))
        if path.startswith("/search/"):
            query = request.url.params.get("query", "").casefold()
            name = SEARCH_FIXTURES.get((path, query))
            return httpx.Response(200, json=fixture(name) if name else EMPTY_SEARCH)
        return httpx.Response(404, json={"status_code": 34})

    respx_mock.route(host="api.themoviedb.org").mock(side_effect=handler)
    return seen


def answer(**fields: Any) -> dict[str, Any]:
    """A complete LLM answer: the given fields, everything else empty."""
    base: dict[str, Any] = {
        "prompt_type": "taste_led",
        "seeds": [],
        "required_genres": [],
        "excluded_genres": [],
        "preferred_genres": [],
        "required_keywords": [],
        "excluded_keywords": [],
        "preferred_keywords": [],
        "people": [],
        "year_from": None,
        "year_to": None,
        "runtime_min": None,
        "runtime_max": None,
        "original_language": None,
        "popularity": "any",
        "mood_text": None,
    }
    return {**base, **fields}


@dataclass
class FakeLlm:
    """Stands in for a provider's chat model. Answers by prompt text, and records each call.

    An answer is a dict (parsed into the schema), an exception to raise, or a callable that
    returns either.
    """

    answers: dict[str, Any] = field(default_factory=dict)
    usage: tuple[int, int] = (120, 30)
    calls: list[list[BaseMessage]] = field(default_factory=list)
    built_with: list[dict[str, Any]] = field(default_factory=list)

    def with_structured_output(self, schema: Any, **_: Any) -> "FakeLlm._Runnable":
        return FakeLlm._Runnable(self, schema)

    @dataclass
    class _Runnable:
        llm: "FakeLlm"
        schema: Any

        async def ainvoke(self, messages: list[BaseMessage]) -> dict[str, Any]:
            self.llm.calls.append(messages)
            prompt = str(messages[-1].content).removeprefix("<prompt>").removesuffix("</prompt>")
            reply = self.llm.answers[prompt]
            if callable(reply):
                reply = await reply() if inspect.iscoroutinefunction(reply) else reply()
            if isinstance(reply, BaseException):
                raise reply
            raw = AIMessage(
                content=json.dumps(reply),
                usage_metadata={
                    "input_tokens": self.llm.usage[0],
                    "output_tokens": self.llm.usage[1],
                    "total_tokens": sum(self.llm.usage),
                },
            )
            if reply == "unparseable":
                return {"raw": raw, "parsed": None, "parsing_error": ValueError("bad json")}
            # With a JSON Schema dict, LangChain returns the parsed JSON; `ChatLlm` validates it.
            return {"raw": raw, "parsed": reply, "parsing_error": None}


def install_fake_llm(monkeypatch: pytest.MonkeyPatch, fake: FakeLlm) -> FakeLlm:
    def build(provider: KeyType, **kwargs: Any) -> Any:
        fake.built_with.append({"provider": provider, **kwargs})
        return fake

    monkeypatch.setattr(llm_client, "chat_model", build)
    return fake


async def save_keys(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    user_id: UUID,
    public_key: str,
    keys: dict[KeyType, str] | None = None,
) -> None:
    """Store encrypted keys as Settings would (TMDB and Gemini by default)."""
    keys = keys or {KeyType.TMDB: "tmdb-secret-key-1234", KeyType.GEMINI: "AIza-secret-gemini-5678"}
    async with session_factory() as s:
        for key_type, value in keys.items():
            await keys_repo.upsert_api_key(
                s,
                user_id=user_id,
                key_type=key_type.value,
                encrypted_key=KeyEncryptor(public_key).encrypt(value),
                last4=value[-4:],
            )
        await s.commit()
