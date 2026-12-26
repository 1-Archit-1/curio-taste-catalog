"""The text embedded for each title under each variant (see README, "Variants")."""

from types import SimpleNamespace
from typing import Any

from curio.services.media import embedding_text

VARIANTS = (
    "a_soup",
    "b_soup_overview",
    "c_profile",
    "d_profile_genres",
    "e_soup_overview",
    "f_profile_soup",
)
PROFILE_VARIANTS = ("c_profile", "d_profile_genres", "f_profile_soup")


def variant_text(title: dict[str, Any], variant: str, profiles: dict[str, str]) -> str:
    """Text to embed for pool `title` under `variant`. Profile variants need `profiles[key]`."""
    if variant in ("a_soup", "e_soup_overview", "f_profile_soup"):
        lines = [profiles[title["key"]]] if variant == "f_profile_soup" else []
        if title["genres"]:
            lines.append("Genres: " + ", ".join(title["genres"]))
        if title["keywords"]:
            lines.append("Keywords: " + ", ".join(title["keywords"]))
        if title["directors"]:
            lines.append("Director: " + ", ".join(title["directors"]))
        if variant == "e_soup_overview" and title["description"]:
            lines.append(title["description"])
        return "\n".join(lines)
    if variant == "b_soup_overview":
        # Same function as production, so the text is byte-identical by construction.
        return embedding_text(
            SimpleNamespace(
                name=title["name"],
                year=title["year"],
                genres=title["genres"],
                keywords=title["keywords"],
                directors=title["directors"],
                description=title["description"],
            )  # type: ignore[arg-type]
        )
    if variant == "c_profile":
        return profiles[title["key"]]
    if variant == "d_profile_genres":
        text = profiles[title["key"]]
        if title["genres"]:
            text += "\nGenres: " + ", ".join(title["genres"])
        return text
    raise ValueError(f"unknown variant {variant!r}; expected one of {VARIANTS}")
