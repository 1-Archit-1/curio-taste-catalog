"""Build the eval title pool from TMDB: `inputs/pool.json` and `inputs/recs.json`.

    uv run python -m evals.embedding_eval.build_pool [--force]

Collects anchors, their TMDB recommendations, per-prompt candidates (from `titles.PROMPTS`
hints), and per-genre distractors, then hydrates each title once. Raw hydrated titles are cached
under `cache/tmdb/`, so reruns do not refetch. `--force` refetches everything.
"""

import argparse
import asyncio
import dataclasses
import json
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from curio.clients.ratelimit import RateLimiter
from curio.clients.tmdb import TmdbClient, TmdbError, TmdbRef
from evals.embedding_eval.env import load_key
from evals.embedding_eval.titles import ANCHORS, DISTRACTOR_GENRES, PROMPTS

HERE = Path(__file__).parent
INPUTS = HERE / "inputs"
CACHE = HERE / "cache" / "tmdb"
COLLECTED = CACHE / "_collected.json"

REQUESTS_PER_SECOND = 20
HYDRATE_CONCURRENCY = 8
PROMPT_CANDIDATES = 30
DISTRACTOR_SLICE = slice(10, 18)
# The TMDB client calls series "series"; pool keys and the README contract use "tv".
CLIENT_TYPE = {"movie": "movie", "tv": "series"}


def key_of(media_type: str, tmdb_id: int) -> str:
    return f"{media_type}:{tmdb_id}"


def ref_key(media_type: str, ref: TmdbRef) -> str:
    return key_of(media_type, ref.tmdb_id)


def interleave(lists: list[list[str]], limit: int) -> list[str]:
    """Round-robin merge, dropping duplicates, so each source contributes to the first `limit`."""
    seen: set[str] = set()
    merged: list[str] = []
    for i in range(max((len(lst) for lst in lists), default=0)):
        for lst in lists:
            if i < len(lst) and lst[i] not in seen:
                seen.add(lst[i])
                merged.append(lst[i])
    return merged[:limit]


class Collector:
    def __init__(self, client: TmdbClient) -> None:
        self.client = client
        self.roles: dict[str, set[str]] = {}
        self.recs: dict[str, list[str]] = {}
        self.unresolved: list[str] = []
        self._keyword_ids: dict[str, int | None] = {}
        self._person_ids: dict[str, int | None] = {}

    def add(self, key: str, role: str) -> None:
        self.roles.setdefault(key, set()).add(role)

    async def keyword_id(self, name: str) -> int | None:
        if name not in self._keyword_ids:
            found = await self.client.search_keywords(name)
            exact = [k.id for k in found if k.name.strip().lower() == name.lower()]
            self._keyword_ids[name] = exact[0] if exact else None
            if not exact:
                self.unresolved.append(f"keyword:{name}")
        return self._keyword_ids[name]

    async def person_id(self, name: str) -> int | None:
        if name not in self._person_ids:
            found = await self.client.search_people(name)
            exact = [p.id for p in found if p.name.strip().lower() == name.lower()]
            self._person_ids[name] = exact[0] if exact else None
            if not exact:
                self.unresolved.append(f"person:{name}")
        return self._person_ids[name]

    async def run_query(self, media_type: str, query: dict[str, Any]) -> list[str]:
        filters: dict[str, Any] = {"sort_by": "vote_count.desc", **query.get("discover", {})}
        names = query.get("keywords", [])
        if names:
            ids = [i for i in [await self.keyword_id(n) for n in names] if i is not None]
            if not ids:
                return []
            filters["with_keywords"] = "|".join(str(i) for i in ids)
        people = query.get("people", [])
        if people:
            ids = [i for i in [await self.person_id(n) for n in people] if i is not None]
            if not ids:
                return []
            filters["with_people"] = "|".join(str(i) for i in ids)
        keys: list[str] = []
        for page in range(1, query.get("pages", 1) + 1):
            refs = await self.client.discover(CLIENT_TYPE[media_type], page=page, **filters)
            keys += [ref_key(media_type, r) for r in refs]
        return keys

    async def collect_anchors(self) -> None:
        async def one(media_type: str, tmdb_id: int) -> None:
            anchor = key_of(media_type, tmdb_id)
            self.add(anchor, "anchor")
            refs = await self.client.recommendations(CLIENT_TYPE[media_type], tmdb_id)
            self.recs[anchor] = [ref_key(media_type, r) for r in refs]
            for rec in self.recs[anchor]:
                self.add(rec, "rec")

        await asyncio.gather(*(one(mt, tid) for mt, tid, _, _ in ANCHORS))

    async def collect_prompts(self) -> None:
        for prompt in PROMPTS:
            mt = prompt["media_type"]
            hints = prompt["hints"]
            sources: list[list[str]] = []
            for query in hints.get("queries", []):
                sources.append(await self.run_query(mt, query))
            for seed_type, seed_id in hints.get("seeds", []):
                recs = await self.client.recommendations(CLIENT_TYPE[seed_type], seed_id)
                sources.append([ref_key(seed_type, r) for r in recs])
                similar = await self.client.similar(CLIENT_TYPE[seed_type], seed_id)
                sources.append([ref_key(seed_type, r) for r in similar])
            for key in interleave(sources, PROMPT_CANDIDATES):
                self.add(key, f"prompt:{prompt['id']}")

    async def collect_distractors(self) -> None:
        for mt, genres in DISTRACTOR_GENRES.items():
            for genre_id in genres:
                refs = await self.client.discover(
                    CLIENT_TYPE[mt], with_genres=str(genre_id), sort_by="vote_count.desc"
                )
                for ref in refs[DISTRACTOR_SLICE]:
                    self.add(ref_key(mt, ref), "distractor")


def _cache_path(key: str) -> Path:
    return CACHE / f"{key.replace(':', '_')}.json"


async def hydrate_all(client: TmdbClient, keys: list[str]) -> tuple[dict[str, dict], int]:
    """Return `{key: raw hydrated title}` (cached on disk) and the count of failed fetches."""
    sem = asyncio.Semaphore(HYDRATE_CONCURRENCY)
    titles: dict[str, dict] = {}
    failed = 0

    async def one(key: str) -> None:
        nonlocal failed
        path = _cache_path(key)
        if path.exists():
            raw = json.loads(path.read_text())
        else:
            mt, _, tmdb_id = key.partition(":")
            async with sem:
                try:
                    title = await client.hydrate(CLIENT_TYPE[mt], int(tmdb_id))
                except TmdbError as exc:
                    print(f"  hydrate failed for {key}: {exc}", file=sys.stderr)
                    failed += 1
                    return
            raw = dataclasses.asdict(title) if title else {"missing": True}
            path.write_text(json.dumps(raw, default=str))
        if not raw.get("missing"):
            titles[key] = raw

    await asyncio.gather(*(one(k) for k in keys))
    return titles, failed


def pool_item(key: str, raw: dict, roles: set[str]) -> dict[str, Any]:
    mt = key.partition(":")[0]
    return {
        "key": key,
        "media_type": mt,
        "tmdb_id": raw["tmdb_id"],
        "name": raw["name"],
        "year": raw["year"],
        "genres": raw["genres"],
        "keywords": raw["keywords"],
        "directors": raw["directors"],
        "description": raw["description"],
        "vote_count": raw["vote_count"],
        "popularity": raw["popularity"],
        "original_language": raw["original_language"],
        "runtime": raw["runtime"],
        "roles": sorted(roles),
    }


async def build(force: bool) -> None:
    INPUTS.mkdir(exist_ok=True)
    if force and CACHE.exists():
        shutil.rmtree(CACHE)
    CACHE.mkdir(parents=True, exist_ok=True)
    limiter = RateLimiter(REQUESTS_PER_SECOND)
    async with TmdbClient(load_key("TMDB_API_KEY"), limiter) as client:
        if COLLECTED.exists():
            saved = json.loads(COLLECTED.read_text())
            roles = {k: set(v) for k, v in saved["roles"].items()}
            recs: dict[str, list[str]] = saved["recs"]
            unresolved: list[str] = saved["unresolved"]
            print(f"Reusing collected candidates from {COLLECTED.relative_to(HERE)}")
        else:
            collector = Collector(client)
            await collector.collect_anchors()
            await collector.collect_prompts()
            await collector.collect_distractors()
            roles, recs, unresolved = collector.roles, collector.recs, collector.unresolved
            COLLECTED.write_text(
                json.dumps(
                    {
                        "roles": {k: sorted(v) for k, v in roles.items()},
                        "recs": recs,
                        "unresolved": unresolved,
                    }
                )
            )
        print(f"Collected {len(roles)} candidate titles; hydrating")
        raw_titles, failed = await hydrate_all(client, sorted(roles))

    pool: list[dict[str, Any]] = []
    dropped = Counter()
    for key in sorted(raw_titles):
        raw = raw_titles[key]
        if raw["media_type"] != CLIENT_TYPE[key.partition(":")[0]]:
            dropped["media type mismatch"] += 1
        elif not raw["description"] and not raw["genres"]:
            dropped["no overview and no genres"] += 1
        else:
            pool.append(pool_item(key, raw, roles[key]))
    dropped["not found or fetch failed"] = len(roles) - len(raw_titles)
    in_pool = {p["key"] for p in pool}
    pool_recs = {a: [r for r in recs[a] if r in in_pool] for a in sorted(recs) if a in in_pool}

    (INPUTS / "pool.json").write_text(json.dumps(pool, indent=1, ensure_ascii=False) + "\n")
    (INPUTS / "recs.json").write_text(json.dumps(pool_recs, indent=1) + "\n")

    print(f"\nPool: {len(pool)} titles ({failed} fetch failures)")
    print("By media type:", dict(Counter(p["media_type"] for p in pool)))
    role_counts = Counter(r for p in pool for r in p["roles"])
    print("By role:")
    for role, n in sorted(role_counts.items()):
        print(f"  {role}: {n}")
    print("Dropped:", {k: v for k, v in dropped.items() if v})
    if pool_recs:
        mean = sum(len(v) for v in pool_recs.values()) / len(pool_recs)
        print(f"Recs: mean {mean:.1f} in-pool recs per anchor ({len(pool_recs)} anchors)")
    missing = [key_of(mt, tid) for mt, tid, _, _ in ANCHORS if key_of(mt, tid) not in in_pool]
    print("Anchors missing from pool:", missing or "none")
    print("Unresolved keywords/people:", unresolved or "none")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="refetch everything from TMDB")
    args = parser.parse_args()
    asyncio.run(build(args.force))


if __name__ == "__main__":
    main()
