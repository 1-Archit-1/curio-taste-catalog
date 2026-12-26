"""Anchor titles, eval prompts, and the TMDB retrieval hints that fill each prompt's pool slice.

`media_type` is `"movie"` or `"tv"`, matching the `<media_type>:<tmdb_id>` pool keys. The TMDB
client calls series `"series"`, so `build_pool` converts at the client boundary.

Hints mimic ADR 0008 recipe retrieval (keywords, people, genres, similar-to seeds) and are
resolved to TMDB IDs by `build_pool` at build time:

    {"queries": [{"keywords": [...], "people": [...], "discover": {...}, "pages": 1}, ...],
     "seeds": [("movie", 520023)]}

- `keywords`: exact keyword names, OR-ed together into `with_keywords`.
- `people`: exact person names, OR-ed together into `with_people` (movies only).
- `discover`: extra TMDB discover filters. `sort_by` defaults to `vote_count.desc`.
- `seeds`: titles whose TMDB recommendations and similar lists join the candidates.
"""

from typing import Any, NotRequired, TypedDict

# (media_type, tmdb_id, name, year). Years are TMDB's release years.
ANCHORS: list[tuple[str, int, str, int]] = [
    # Movies
    ("movie", 807, "Se7en", 1995),
    ("movie", 1949, "Zodiac", 2007),
    ("movie", 64690, "Drive", 2011),
    ("movie", 949, "Heat", 1995),
    ("movie", 77, "Memento", 2000),
    ("movie", 670, "Oldboy", 2003),
    ("movie", 11423, "Memories of Murder", 2003),
    ("movie", 244786, "Whiplash", 2014),
    ("movie", 76341, "Mad Max: Fury Road", 2015),
    ("movie", 473033, "Uncut Gems", 2019),
    ("movie", 313922, "Green Room", 2016),
    ("movie", 9602, "Coming to America", 1988),
    ("movie", 198663, "The Maze Runner", 2014),
    ("movie", 520023, "Bodies Bodies Bodies", 2022),
    ("movie", 329865, "Arrival", 2016),
    ("movie", 335984, "Blade Runner 2049", 2017),
    ("movie", 438631, "Dune", 2021),
    ("movie", 346648, "Paddington 2", 2017),
    ("movie", 129, "Spirited Away", 2001),
    ("movie", 76, "Before Sunrise", 1995),
    ("movie", 153, "Lost in Translation", 2003),
    ("movie", 493922, "Hereditary", 2018),
    ("movie", 419430, "Get Out", 2017),
    ("movie", 120467, "The Grand Budapest Hotel", 2014),
    ("movie", 8363, "Superbad", 2007),
    ("movie", 1541, "Thelma & Louise", 1991),
    ("movie", 773, "Little Miss Sunshine", 2006),
    ("movie", 3133, "Badlands", 1973),
    ("movie", 496243, "Parasite", 2019),
    ("movie", 13855, "The Chaser", 2008),
    ("movie", 161, "Ocean's Eleven", 2001),
    ("movie", 546554, "Knives Out", 2019),
    ("movie", 771, "Home Alone", 1990),
    ("movie", 10719, "Elf", 2003),
    ("movie", 515042, "Free Solo", 2018),
    ("movie", 313369, "La La Land", 2016),
    ("movie", 862, "Toy Story", 1995),
    ("movie", 194, "Amélie", 2001),
    ("movie", 94329, "The Raid", 2012),
    ("movie", 10625, "Mean Girls", 2004),
    ("movie", 666277, "Past Lives", 2023),
    ("movie", 565743, "The Vast of Night", 2019),
    ("movie", 220289, "Coherence", 2014),
    ("movie", 188166, "Blue Ruin", 2014),
    # Series
    ("tv", 95396, "Severance", 2022),
    ("tv", 70523, "Dark", 2017),
    ("tv", 83867, "Andor", 2022),
    ("tv", 63639, "The Expanse", 2015),
    ("tv", 81349, "Devs", 2020),
    ("tv", 54344, "The Leftovers", 2014),
    ("tv", 62560, "Mr. Robot", 2015),
    ("tv", 60622, "Fargo", 2014),
    ("tv", 76331, "Succession", 2018),
    ("tv", 204154, "Scavengers Reign", 2023),
    ("tv", 42009, "Black Mirror", 2011),
    ("tv", 2316, "The Office", 2005),
    ("tv", 8592, "Parks and Recreation", 2009),
    ("tv", 48891, "Brooklyn Nine-Nine", 2013),
    ("tv", 67070, "Fleabag", 2016),
    ("tv", 1396, "Breaking Bad", 2008),
    ("tv", 46648, "True Detective", 2014),
    ("tv", 66732, "Stranger Things", 2016),
    ("tv", 136315, "The Bear", 2022),
    ("tv", 97546, "Ted Lasso", 2020),
    ("tv", 68595, "Planet Earth II", 2016),
    ("tv", 1429, "Attack on Titan", 2013),
    ("tv", 30991, "Cowboy Bebop", 1998),
    ("tv", 61222, "BoJack Horseman", 2014),
    ("tv", 93405, "Squid Game", 2021),
    ("tv", 111625, "Dash & Lily", 2020),
    ("tv", 65494, "The Crown", 2016),
    ("tv", 67744, "Mindhunter", 2017),
    ("tv", 1425, "House of Cards", 2013),
]


class Prompt(TypedDict):
    id: str
    media_type: str
    prompt_type: str  # like_title | topic | mood | taste_led | mixed (ADR 0008)
    text: str  # what the user types
    # Soft part only, the text that gets embedded and judged (ADR 0008 §4: the compile step moves
    # hard constraints into SQL filters). Defaults to `text`; read it with `query_text()`.
    query_text: NotRequired[str]
    # Hard filters applied to the candidate pool: `original_language` (equals) and
    # `exclude_genres` (title has none of these genres). See `matches_filters`.
    filters: NotRequired[dict[str, Any]]
    hints: dict[str, Any]


def query_text(prompt: Prompt) -> str:
    """The text embedded as the query and shown to the judge."""
    return prompt.get("query_text", prompt["text"])


def matches_filters(title: dict[str, Any], filters: dict[str, Any]) -> bool:
    """Whether pool `title` passes a prompt's hard `filters` (the SQL side of the compile)."""
    unknown = set(filters) - {"original_language", "exclude_genres"}
    if unknown:
        raise ValueError(f"unknown prompt filters {sorted(unknown)}")
    if (
        "original_language" in filters
        and title["original_language"] != filters["original_language"]
    ):
        return False
    return not set(filters.get("exclude_genres", ())) & set(title["genres"])


PROMPTS: list[Prompt] = [
    {
        "id": "road",
        "media_type": "movie",
        "prompt_type": "mood",
        "text": "melancholic road thrillers",
        "hints": {
            "queries": [
                {"keywords": ["road movie", "road trip"], "discover": {"vote_count.gte": 200}},
                {
                    "keywords": ["road trip"],
                    "discover": {"with_genres": "53|80", "vote_count.gte": 100},
                },
            ]
        },
    },
    {
        "id": "bodies",
        "media_type": "movie",
        "prompt_type": "like_title",
        "text": "movies like Bodies Bodies Bodies",
        "hints": {"seeds": [("movie", 520023)]},
    },
    {
        "id": "korean90s",
        "media_type": "movie",
        "prompt_type": "mixed",
        "text": "90s Korean thrillers under 100 minutes",
        "query_text": "Korean thrillers",
        "filters": {"original_language": "ko"},
        "hints": {
            "queries": [
                {
                    "discover": {
                        "with_original_language": "ko",
                        "primary_release_date.gte": "1990-01-01",
                        "primary_release_date.lte": "1999-12-31",
                        "with_genres": "53|80",
                        "with_runtime.lte": 100,
                        "vote_count.gte": 5,
                    }
                },
                {
                    "discover": {
                        "with_original_language": "ko",
                        "primary_release_date.gte": "1990-01-01",
                        "primary_release_date.lte": "1999-12-31",
                        "vote_count.gte": 10,
                    }
                },
            ]
        },
    },
    {
        "id": "villeneuve",
        "media_type": "movie",
        "prompt_type": "mixed",
        "text": "Villeneuve-style sci-fi",
        "hints": {
            "queries": [
                {"people": ["Denis Villeneuve"], "discover": {"vote_count.gte": 100}},
                {"discover": {"with_genres": "878", "vote_count.gte": 3000}},
            ]
        },
    },
    {
        "id": "hidden",
        "media_type": "movie",
        "prompt_type": "taste_led",
        "text": "hidden gems, no horror",
        "query_text": "hidden gems",
        "filters": {"exclude_genres": ["Horror"]},
        "hints": {
            "queries": [
                {
                    "discover": {
                        "vote_average.gte": 7,
                        "vote_count.gte": 100,
                        "vote_count.lte": 1500,
                        "without_genres": "27",
                    },
                    "pages": 2,
                }
            ]
        },
    },
    {
        "id": "cozy",
        "media_type": "movie",
        "prompt_type": "mood",
        "text": "cozy feel-good comedies",
        "hints": {
            "queries": [
                {
                    "keywords": ["feelgood", "heartwarming"],
                    "discover": {"with_genres": "35", "vote_count.gte": 100},
                },
                {"discover": {"with_genres": "35,10751", "vote_count.gte": 1000}},
            ]
        },
    },
    {
        "id": "heist",
        "media_type": "movie",
        "prompt_type": "topic",
        "text": "heist movies with a clever twist",
        "hints": {
            "queries": [{"keywords": ["heist"], "discover": {"vote_count.gte": 200}, "pages": 2}]
        },
    },
    {
        "id": "love",
        "media_type": "movie",
        "prompt_type": "taste_led",
        "text": "something I'd love",
        "hints": {},
    },
    {
        "id": "christmas",
        "media_type": "tv",
        "prompt_type": "topic",
        "text": "shows which are christmas themed",
        "hints": {
            "queries": [
                {"keywords": ["christmas"], "discover": {"vote_count.gte": 5}, "pages": 2},
                {"keywords": ["christmas special"], "discover": {"vote_count.gte": 5}},
            ]
        },
    },
    {
        "id": "mindbend",
        "media_type": "tv",
        "prompt_type": "mood",
        "text": "slow-burn mind-bending sci-fi series",
        "hints": {
            "queries": [
                {
                    "keywords": ["mind-bending", "time travel", "simulated reality"],
                    "discover": {"with_genres": "10765|9648", "vote_count.gte": 50},
                },
                {"discover": {"with_genres": "10765", "vote_count.gte": 1000}},
            ]
        },
    },
    {
        "id": "workplace",
        "media_type": "tv",
        "prompt_type": "topic",
        "text": "workplace comedies",
        "hints": {
            "queries": [
                {"keywords": ["workplace comedy"], "discover": {"vote_count.gte": 50}},
                {
                    "keywords": ["office"],
                    "discover": {"with_genres": "35", "vote_count.gte": 100},
                },
            ]
        },
    },
    {
        "id": "political",
        "media_type": "tv",
        "prompt_type": "mood",
        "text": "dark political dramas",
        "hints": {
            "queries": [
                {
                    "keywords": ["politics", "political drama", "political intrigue"],
                    "discover": {"with_genres": "18|10768", "vote_count.gte": 100},
                }
            ]
        },
    },
]

# TMDB genre lists (id -> name). `build_pool` takes ~8 well-known, not-quite-top titles from each
# as negatives (discover by `vote_count.desc`, results 10-18 of page 1).
DISTRACTOR_GENRES: dict[str, dict[int, str]] = {
    "movie": {
        28: "Action",
        12: "Adventure",
        16: "Animation",
        35: "Comedy",
        80: "Crime",
        99: "Documentary",
        18: "Drama",
        10751: "Family",
        14: "Fantasy",
        36: "History",
        27: "Horror",
        10402: "Music",
        9648: "Mystery",
        10749: "Romance",
        878: "Science Fiction",
        10770: "TV Movie",
        53: "Thriller",
        10752: "War",
        37: "Western",
    },
    "tv": {
        10759: "Action & Adventure",
        16: "Animation",
        35: "Comedy",
        80: "Crime",
        99: "Documentary",
        18: "Drama",
        10751: "Family",
        10762: "Kids",
        9648: "Mystery",
        10763: "News",
        10764: "Reality",
        10765: "Sci-Fi & Fantasy",
        10766: "Soap",
        10767: "Talk",
        10768: "War & Politics",
        37: "Western",
    },
}
