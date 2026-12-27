"""Helpers for the baseline tests: an in-memory TMDB served through respx, and an embedder that
places titles by their genre and keyword words, so similarity is predictable without a model."""

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

import httpx
import numpy as np
import pytest
import respx

from curio.clients.embeddings import EMBEDDING_DIMENSIONS
from curio.services import media as media_service
from curio.settings import Settings

TMDB = "https://api.themoviedb.org/3"
PAGE_SIZE = 20
GENRES = {18: "Drama", 27: "Horror", 35: "Comedy", 10749: "Romance", 99: "Documentary"}


@dataclass
class FakeTitle:
    tmdb_id: int
    media_type: str = "movie"
    genres: Sequence[int] = (18,)
    keywords: Sequence[tuple[int, str]] = ()
    rating: float = 7.5
    votes: int = 1000
    popularity: float = 20.0
    year: int = 2020
    language: str = "en"
    runtime: int = 100
    directors: Sequence[str] = ()
    collection_id: int | None = None
    imdb: bool = True

    @property
    def name(self) -> str:
        return f"Title {self.tmdb_id}"

    def detail(self) -> dict:
        date = f"{self.year}-06-01"
        data = {
            "id": self.tmdb_id,
            "overview": f"About {self.name}.",
            "vote_average": self.rating,
            "vote_count": self.votes,
            "popularity": self.popularity,
            "poster_path": f"/p{self.tmdb_id}.jpg",
            "original_language": self.language,
            "genres": [{"id": g, "name": GENRES[g]} for g in self.genres],
            "external_ids": {"imdb_id": f"tt{self.tmdb_id:07d}" if self.imdb else None},
        }
        keywords = [{"id": i, "name": n} for i, n in self.keywords]
        if self.media_type == "movie":
            data |= {
                "title": self.name,
                "release_date": date,
                "runtime": self.runtime,
                "keywords": {"keywords": keywords},
                "credits": {
                    "cast": [],
                    "crew": [{"job": "Director", "name": d} for d in self.directors],
                },
                "belongs_to_collection": (
                    {"id": self.collection_id, "name": f"Collection {self.collection_id}"}
                    if self.collection_id
                    else None
                ),
            }
        else:
            data |= {
                "name": self.name,
                "first_air_date": date,
                "episode_run_time": [self.runtime],
                "keywords": {"results": keywords},
                "credits": {"cast": [], "crew": []},
                "created_by": [{"name": d} for d in self.directors],
            }
        return data

    def ref(self) -> dict:
        date_key = "release_date" if self.media_type == "movie" else "first_air_date"
        name_key = "title" if self.media_type == "movie" else "name"
        return {
            "id": self.tmdb_id,
            name_key: self.name,
            date_key: f"{self.year}-06-01",
            "popularity": self.popularity,
        }


@dataclass
class FakeTmdb:
    """Titles by `(media_type, tmdb_id)`, recommendation and similar lists, and discover."""

    titles: dict[tuple[str, int], FakeTitle] = field(default_factory=dict)
    recommendations: dict[tuple[str, int], list[int]] = field(default_factory=dict)
    similar: dict[tuple[str, int], list[int]] = field(default_factory=dict)
    detail_calls: list[tuple[str, int]] = field(default_factory=list)
    discover_params: list[dict[str, str]] = field(default_factory=list)

    def add(self, *titles: FakeTitle) -> None:
        for t in titles:
            self.titles[(t.media_type, t.tmdb_id)] = t

    def _page(self, media_type: str, ids: Sequence[int], page: int) -> dict:
        chunk = ids[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        return {
            "page": page,
            "results": [self.titles[(media_type, i)].ref() for i in chunk],
            "total_pages": max(1, -(-len(ids) // PAGE_SIZE)),
        }

    def _discover(self, media_type: str, params: httpx.QueryParams) -> list[int]:
        self.discover_params.append(dict(params))
        need_genres = {int(g) for g in params.get("with_genres", "").split(",") if g}
        no_genres = {int(g) for g in params.get("without_genres", "").split(",") if g}
        any_keywords = {int(k) for k in params.get("with_keywords", "").split("|") if k}
        language = params.get("with_original_language")
        ids = []
        for (kind, tmdb_id), t in sorted(self.titles.items()):
            keywords = {k for k, _ in t.keywords}
            if kind != media_type or not need_genres <= set(t.genres):
                continue
            if no_genres & set(t.genres) or (any_keywords and not any_keywords & keywords):
                continue
            if language and t.language != language:
                continue
            ids.append(tmdb_id)
        return ids

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/3")
        page = int(request.url.params.get("page", "1"))
        if m := re.fullmatch(r"/discover/(movie|tv)", path):
            media_type = "movie" if m[1] == "movie" else "series"
            ids = self._discover(media_type, request.url.params)
            return httpx.Response(200, json=self._page(media_type, ids, page))
        if m := re.fullmatch(r"/(movie|tv)/(\d+)(?:/(recommendations|similar))?", path):
            media_type = "movie" if m[1] == "movie" else "series"
            key = (media_type, int(m[2]))
            if m[3]:
                lists = self.recommendations if m[3] == "recommendations" else self.similar
                return httpx.Response(200, json=self._page(media_type, lists.get(key, []), page))
            if key not in self.titles:
                return httpx.Response(404, json={"status_code": 34})
            self.detail_calls.append(key)
            return httpx.Response(200, json=self.titles[key].detail())
        return httpx.Response(404, json={"status_code": 34})


def install_fake_tmdb(respx_mock: respx.MockRouter, tmdb: FakeTmdb) -> FakeTmdb:
    respx_mock.route(host="api.themoviedb.org").mock(side_effect=tmdb.handler)
    return tmdb


def _word_axis(word: str) -> int:
    return int(hashlib.sha256(word.encode()).hexdigest(), 16) % EMBEDDING_DIMENSIONS


def text_vector(text: str) -> list[float]:
    """A unit vector with one unit per genre or keyword word in `text` ("Genres:" and
    "Keywords:" lines of `embedding_text`, or a mood text)."""
    words: list[str] = []
    for line in text.splitlines():
        if line.startswith(("Genres:", "Keywords:")):
            words += [w.strip().casefold() for w in line.split(":", 1)[1].split(",")]
    if not any(line.startswith(("Genres:", "Keywords:")) for line in text.splitlines()):
        words = [w.casefold() for w in re.findall(r"[a-zA-Z]+", text)]
    vector = np.zeros(EMBEDDING_DIMENSIONS, dtype=np.float32)
    for word in filter(None, words):
        vector[_word_axis(word)] += 1.0
    if not vector.any():
        vector[EMBEDDING_DIMENSIONS - 1] = 1.0
    return list(vector / np.linalg.norm(vector))


class WordEmbedder:
    """Stands in for the local model. Records how many texts it embedded."""

    def __init__(self, settings: Settings) -> None:
        self.model_id = settings.embedding_model
        self.documents: list[str] = []
        self.queries: list[str] = []

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.documents += texts
        return [text_vector(t) for t in texts]

    async def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        self.queries += texts
        return [text_vector(t) for t in texts]


def install_word_embedder(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> WordEmbedder:
    embedder = WordEmbedder(settings)
    monkeypatch.setattr(media_service, "get_embedder", lambda _settings: embedder)
    return embedder
