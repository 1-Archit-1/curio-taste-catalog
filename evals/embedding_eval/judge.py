"""LLM relevance judgments for the prompt -> title part of the eval.

For every prompt except `love` (a taste-led control that means nothing without a user's taste)
the judge grades each title that appears in any model x variant top-10 for that prompt:
0 = not a match, 1 = partial, 2 = clear match. It grades against the prompt's `query_text` (the
soft part, ADR 0008 §4) and is told the prompt's hard `filters` were already applied.
It sees TMDB facts only, never the LLM profile, so profile variants get no advantage.
Grades are cached in `inputs/judgments.json` (`{prompt_id: {key: grade}}`) and graded keys are
never sent again.
"""

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from evals.embedding_eval.profiles import (
    API,
    MAX_HTTP_RETRIES,
    BatchError,
    Gemini,
    ModelUnavailable,
    QuotaError,
    _retry_delay,
    write_json,
)
from evals.embedding_eval.titles import PROMPTS, query_text

HERE = Path(__file__).parent
INPUTS = HERE / "inputs"
JUDGMENTS_PATH = INPUTS / "judgments.json"
META_PATH = INPUTS / "judgments_meta.json"
JUDGE_MODEL = "gemini-3.5-flash-lite"
UNJUDGED_PROMPTS = ("love",)
BATCH_SIZE = 25
VALIDATION_ATTEMPTS = 3
MAX_KEYWORDS = 15
TEMPERATURE = 0.0
SYSTEM_PROMPT = (
    "You grade how well films and TV series match a viewer's search prompt for a "
    "recommendation engine. Grade each title: 0 = not a match, 1 = partial match, "
    "2 = clear match. Hard filters such as year range, runtime, language and excluded genres "
    "are applied separately by SQL; grade only how well the title matches the prompt's topic, "
    "mood, tone and style. Judge from the facts given, and use your own knowledge of the title "
    "where the facts are thin."
)
USER_TEMPLATE = (
    "Prompt: {prompt}\n\nGrade each title below for this prompt. Return a JSON array with one "
    "object per title, each with `key` (copied exactly from the input) and `grade` (0, 1 or "
    "2).\n\n{titles}"
)
FILTER_NOTE = (
    "Hard filters were already applied by SQL, and every title below satisfies them: {filters}. "
    "The prompt below is only the soft part of the request. Do not grade on year, runtime, "
    "language or genre exclusions.\n\n"
)
RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {"key": {"type": "STRING"}, "grade": {"type": "INTEGER"}},
        "required": ["key", "grade"],
    },
}


class JudgeClient(Gemini):
    """`profiles.Gemini` with the judge's system prompt, schema and temperature."""

    def judge(self, model: str, user_text: str) -> str:
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": {
                "temperature": TEMPERATURE,
                "responseMimeType": "application/json",
                "responseSchema": RESPONSE_SCHEMA,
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
                    raise RuntimeError(
                        f"Gemini returned HTTP {resp.status_code}: {resp.text[:300]}"
                    )
                status, retry_after = f"HTTP {resp.status_code}", resp.headers.get("Retry-After")
            if attempt == MAX_HTTP_RETRIES:
                raise QuotaError(f"Gemini kept failing ({status}) after {attempt} retries")
            delay = _retry_delay(retry_after, attempt)
            print(f"  {status}; waiting {delay:.0f}s", file=sys.stderr)
            time.sleep(delay)
        raise AssertionError("unreachable")


def title_facts(title: dict[str, Any]) -> dict[str, Any]:
    """TMDB facts only. Deliberately excludes the LLM profile."""
    return {
        "key": title["key"],
        "type": "film" if title["media_type"] == "movie" else "series",
        "name": title["name"],
        "year": title["year"],
        "genres": title["genres"],
        "keywords": title["keywords"][:MAX_KEYWORDS],
        "overview": title["description"],
        "original_language": title["original_language"],
        "runtime": title["runtime"],
    }


def parse_grades(text: str, keys: list[str]) -> tuple[dict[str, int], list[str]]:
    """Valid grades among `keys`, plus problems. Titles missing, repeated or graded outside
    0-2 are left out so the caller retries only those."""
    try:
        pairs = [(item["key"], item["grade"]) for item in json.loads(text)]
    except (ValueError, KeyError, TypeError):
        raise BatchError("response is not a JSON array of {key, grade}") from None
    counts: dict[str, int] = {}
    for key, _ in pairs:
        counts[key] = counts.get(key, 0) + 1
    good = {k: g for k, g in pairs if k in keys and counts[k] == 1 and g in (0, 1, 2)}
    problems = []
    if len(good) < len(keys):
        problems.append(
            f"missing, duplicated or invalid grade: {[k for k in keys if k not in good]}"
        )
    return good, problems


def load_judgments() -> dict[str, dict[str, int]]:
    return json.loads(JUDGMENTS_PATH.read_text()) if JUDGMENTS_PATH.exists() else {}


def judged_prompts() -> list[dict[str, Any]]:
    return [p for p in PROMPTS if p["id"] not in UNJUDGED_PROMPTS]


def judge_missing(wanted: dict[str, set[str]], pool_by_key: dict[str, dict[str, Any]]) -> int:
    """Grade the titles in `wanted` (`{prompt_id: keys}`) that have no grade yet.

    Returns 0 when everything is graded, 1 if some titles still failed validation, 2 on a
    quota stop. Progress is saved after every batch.
    """
    grades = load_judgments()
    todo = {
        pid: sorted(keys - set(grades.get(pid, {})))
        for pid, keys in wanted.items()
        if keys - set(grades.get(pid, {}))
    }
    if not todo:
        return 0
    print(f"Judging {sum(map(len, todo.values()))} titles across {len(todo)} prompts")
    prompts = {p["id"]: query_text(p) for p in PROMPTS}
    filters = {p["id"]: p["filters"] for p in PROMPTS if p.get("filters")}
    gemini = JudgeClient()
    write_json(
        META_PATH,
        {
            "model": JUDGE_MODEL,
            "temperature": TEMPERATURE,
            "batch_size": BATCH_SIZE,
            "system_prompt": SYSTEM_PROMPT,
            "user_template": USER_TEMPLATE,
            "filter_note": FILTER_NOTE,
            "prompts": {pid: prompts[pid] for pid in sorted({*todo, *grades})},
            "filters": filters,
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    )
    failed: list[str] = []
    try:
        for pid, keys in todo.items():
            for start in range(0, len(keys), BATCH_SIZE):
                remaining = keys[start : start + BATCH_SIZE]
                for attempt in range(1, VALIDATION_ATTEMPTS + 1):
                    user_text = USER_TEMPLATE.format(
                        prompt=prompts[pid],
                        titles=json.dumps(
                            [title_facts(pool_by_key[k]) for k in remaining],
                            ensure_ascii=False,
                            indent=1,
                        ),
                    )
                    if pid in filters:
                        note = FILTER_NOTE.format(filters=json.dumps(filters[pid]))
                        user_text = note + user_text
                    try:
                        good, problems = parse_grades(
                            gemini.judge(JUDGE_MODEL, user_text), remaining
                        )
                    except BatchError as exc:
                        good, problems = {}, [str(exc)]
                    grades.setdefault(pid, {}).update(good)
                    remaining = [k for k in remaining if k not in good]
                    if not remaining:
                        break
                    print(f"  {pid}: attempt {attempt}: {'; '.join(problems)}", file=sys.stderr)
                failed += [f"{pid}/{k}" for k in remaining]
                grades[pid] = dict(sorted(grades[pid].items()))
                write_json(JUDGMENTS_PATH, dict(sorted(grades.items())))
                print(f"  {pid}: {len(grades[pid])} graded (calls={gemini.calls})", flush=True)
    except (QuotaError, ModelUnavailable) as exc:
        print(f"Judge stopped: {exc}. Progress is saved; rerun to resume.", file=sys.stderr)
        return 2
    print(f"Judge calls: {gemini.calls}")
    if failed:
        print(f"{len(failed)} titles failed validation; rerun to retry: {failed}", file=sys.stderr)
        return 1
    return 0
