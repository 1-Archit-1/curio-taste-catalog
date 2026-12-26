"""Write short LLM taste profiles for the pool titles with Gemini.

    uv run python -m evals.embedding_eval.profiles [--force] [--alt]

Default: one profile per pool title -> `inputs/profiles.json` (+ `profiles_meta.json`).
`--alt`: anchors only, written by a second model -> `inputs/profiles_alt.json`
(+ `profiles_alt_meta.json`). Progress is saved after every batch, so an interrupted run
resumes. `--force` discards earlier output and starts over.
"""

import argparse
import json
import re
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from evals.embedding_eval.env import load_key

HERE = Path(__file__).parent
INPUTS = HERE / "inputs"

API = "https://generativelanguage.googleapis.com/v1beta"
BATCH_SIZE = 20
TEMPERATURE = 0.3
MIN_WORDS, MAX_WORDS = 25, 90
VALIDATION_ATTEMPTS = 3
MAX_HTTP_RETRIES = 8
MAX_BACKOFF_SECONDS = 90.0
MAX_KEYWORDS = 20
# Free-tier keys: 2.5 models are closed to new users and the larger 3.x flash models often
# return 503 (high demand), so both runs use lite models from different generations.
PREFERRED_MODEL = "gemini-3.5-flash-lite"
PREFERRED_ALT_MODEL = "gemini-3.1-flash-lite"

SYSTEM_PROMPT = (
    "You write short taste profiles of films and TV series for a recommendation engine. "
    "For each title write 40–60 words describing its themes, tone, mood, setting (era and kind "
    "of place, in general terms), and pacing. Write what it feels like to watch, not what "
    "happens. Do not name the title, characters, actors, director, or specific plot events. "
    "Plain prose, no lists."
)
USER_TEMPLATE = (
    "Write a profile for each title below. Return a JSON array with one object per title, "
    "each with `key` (copied exactly from the input) and `profile`.\n\n{titles}"
)
RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {"key": {"type": "STRING"}, "profile": {"type": "STRING"}},
        "required": ["key", "profile"],
    },
}


class BatchError(Exception):
    """A batch response failed validation."""


class ModelUnavailable(Exception):
    """The model is listed but this key cannot call it (HTTP 404)."""


class QuotaError(Exception):
    """Gemini kept returning 429/5xx after backing off."""


class Gemini:
    def __init__(self) -> None:
        self._http = httpx.Client(
            timeout=180.0, headers={"x-goog-api-key": load_key("GEMINI_API_KEY")}
        )
        self.calls = 0
        self.tokens = {"prompt": 0, "output": 0, "total": 0}

    def list_models(self) -> list[str]:
        names: list[str] = []
        token = None
        while True:
            params: dict[str, Any] = {"pageSize": 200, **({"pageToken": token} if token else {})}
            resp = self._http.get(f"{API}/models", params=params)
            resp.raise_for_status()
            data = resp.json()
            for model in data.get("models", []):
                if "generateContent" in model.get("supportedGenerationMethods", []):
                    names.append(model["name"].removeprefix("models/"))
            token = data.get("nextPageToken")
            if not token:
                return names

    def generate(self, model: str, user_text: str) -> str:
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": {
                "temperature": TEMPERATURE,
                "responseMimeType": "application/json",
                "responseSchema": RESPONSE_SCHEMA,
                # Profiles are short and need no reasoning; thinking tokens only add cost.
                # Gemini 3.x rejects `thinkingBudget: 0`; `minimal` is the lowest level.
                "thinkingConfig": {"thinkingLevel": "minimal"},
            },
        }
        for attempt in range(MAX_HTTP_RETRIES + 1):
            self.calls += 1
            try:
                resp = self._http.post(f"{API}/models/{model}:generateContent", json=body)
            except httpx.TransportError as exc:
                status, retry_after = f"network error ({type(exc).__name__})", None
            else:
                if resp.status_code == 200:
                    return self._extract(resp.json())
                if resp.status_code == 404:
                    raise ModelUnavailable(model)
                if resp.status_code != 429 and resp.status_code < 500:
                    detail = resp.text[:300]
                    raise RuntimeError(f"Gemini returned HTTP {resp.status_code}: {detail}")
                status, retry_after = f"HTTP {resp.status_code}", resp.headers.get("Retry-After")
            if attempt == MAX_HTTP_RETRIES:
                raise QuotaError(f"Gemini kept failing ({status}) after {attempt} retries")
            delay = _retry_delay(retry_after, attempt)
            print(f"  {status}; waiting {delay:.0f}s", file=sys.stderr)
            time.sleep(delay)
        raise AssertionError("unreachable")

    def _extract(self, data: dict[str, Any]) -> str:
        usage = data.get("usageMetadata", {})
        self.tokens["prompt"] += usage.get("promptTokenCount", 0)
        self.tokens["output"] += usage.get("candidatesTokenCount", 0)
        self.tokens["total"] += usage.get("totalTokenCount", 0)
        try:
            return data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError):
            reason = (data.get("candidates") or [{}])[0].get("finishReason")
            raise BatchError(f"no text in response (finishReason={reason})") from None


def _retry_delay(retry_after: str | None, attempt: int) -> float:
    try:
        if retry_after is not None:
            return min(max(float(retry_after), 1.0), MAX_BACKOFF_SECONDS)
    except ValueError:
        pass
    return min(5.0 * 2**attempt, MAX_BACKOFF_SECONDS)


def model_candidates(available: list[str], preferred: str, pattern: str) -> list[str]:
    """`preferred` first when listed, then matching models, newest first."""
    matches = sorted(
        ((float(m.group(1)), name) for name in available if (m := re.fullmatch(pattern, name))),
        reverse=True,
    )
    ordered = [name for _, name in matches]
    return ([preferred] if preferred in available else []) + [n for n in ordered if n != preferred]


def pick_model(gemini: "Gemini", candidates: list[str]) -> str:
    """First candidate this key can actually call (the model list includes retired models)."""
    for name in candidates:
        try:
            gemini.generate(name, 'Profile this title.\n[{"key": "probe:0", "name": "Heat"}]')
            return name
        except ModelUnavailable:
            print(f"  {name} is listed but not callable with this key; trying the next")
    raise RuntimeError("no callable model found")


def title_input(title: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": title["key"],
        "type": "film" if title["media_type"] == "movie" else "series",
        "name": title["name"],
        "year": title["year"],
        "genres": title["genres"],
        "keywords": title["keywords"][:MAX_KEYWORDS],
        "director/creator": title["directors"],
        "overview": title["description"],
    }


def parse_batch(text: str, keys: list[str]) -> tuple[dict[str, str], list[str]]:
    """Valid profiles among `keys`, plus a list of problems for the rest.

    A title missing from the response, returned twice, or outside the word range is left out
    so the caller retries only those titles.
    """
    try:
        items = json.loads(text)
        pairs = [(item["key"], item["profile"].strip()) for item in items]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise BatchError("response is not a JSON array of {key, profile}") from None
    counts = Counter(k for k, _ in pairs)
    good: dict[str, str] = {}
    problems: list[str] = []
    for key, profile in pairs:
        words = len(profile.split())
        if key not in keys or counts[key] > 1:
            continue
        if MIN_WORDS <= words <= MAX_WORDS:
            good[key] = profile
        else:
            problems.append(f"{key}: {words} words")
    missing = [k for k in keys if counts[k] == 0]
    duplicated = sorted(k for k in keys if counts[k] > 1)
    if missing:
        problems.append(f"missing={missing}")
    if duplicated:
        problems.append(f"duplicated={duplicated}")
    return good, problems


def write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    tmp.replace(path)


def run(force: bool, alt: bool) -> int:
    pool = json.loads((INPUTS / "pool.json").read_text())
    if alt:
        pool = [t for t in pool if "anchor" in t["roles"]]
    out_path = INPUTS / ("profiles_alt.json" if alt else "profiles.json")
    meta_path = INPUTS / ("profiles_alt_meta.json" if alt else "profiles_meta.json")

    profiles: dict[str, str] = {}
    if out_path.exists() and not force:
        profiles = json.loads(out_path.read_text())
    todo = [t for t in pool if t["key"] not in profiles]
    print(f"{len(pool)} titles, {len(profiles)} already profiled, {len(todo)} to write")
    if not todo and meta_path.exists():
        return 0

    gemini = Gemini()
    available = gemini.list_models()
    if alt:
        pattern, preferred = r"gemini-(\d+(?:\.\d+)?)-flash-lite", PREFERRED_ALT_MODEL
    else:
        pattern, preferred = r"gemini-(\d+(?:\.\d+)?)-flash-lite", PREFERRED_MODEL
    model = pick_model(gemini, model_candidates(available, preferred, pattern))
    print(f"Model: {model}")
    write_json(
        meta_path,
        {
            "model": model,
            "temperature": TEMPERATURE,
            "batch_size": BATCH_SIZE,
            "system_prompt": SYSTEM_PROMPT,
            "user_template": USER_TEMPLATE,
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    )

    failed: list[str] = []
    for start in range(0, len(todo), BATCH_SIZE):
        batch = todo[start : start + BATCH_SIZE]
        remaining = batch
        for attempt in range(1, VALIDATION_ATTEMPTS + 1):
            user_text = USER_TEMPLATE.format(
                titles=json.dumps([title_input(t) for t in remaining], ensure_ascii=False, indent=1)
            )
            want = [t["key"] for t in remaining]
            try:
                good, problems = parse_batch(gemini.generate(model, user_text), want)
            except BatchError as exc:
                good, problems = {}, [str(exc)]
            profiles.update(good)
            remaining = [t for t in remaining if t["key"] not in profiles]
            if not remaining:
                break
            print(f"  batch at {start}: attempt {attempt}: {'; '.join(problems)}", file=sys.stderr)
        failed += [t["key"] for t in remaining]
        write_json(out_path, dict(sorted(profiles.items())))
        print(f"  {len(profiles)}/{len(pool)} profiled (calls={gemini.calls})", flush=True)

    t = gemini.tokens
    print(
        f"LLM calls: {gemini.calls}; tokens: prompt={t['prompt']} output={t['output']} "
        f"total={t['total']}"
    )
    if failed:
        print(f"{len(failed)} titles failed validation; rerun to retry: {failed}", file=sys.stderr)
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="discard earlier output")
    parser.add_argument("--alt", action="store_true", help="anchors only, with a second model")
    args = parser.parse_args()
    try:
        code = run(args.force, args.alt)
    except QuotaError as exc:
        print(f"Stopped: {exc}. Progress is saved; rerun to resume.", file=sys.stderr)
        code = 2
    sys.exit(code)


if __name__ == "__main__":
    main()
