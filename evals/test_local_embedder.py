"""Real-model check of the production embedder (#41), ported from `embedders.py --sanity`.

Opt-in like every eval: `uv run pytest -m eval evals/test_local_embedder.py`. The first run
downloads about 1.26 GB into `EMBEDDING_CACHE_DIR` (default `~/.cache/curio/models`).
"""

import numpy as np

from curio.clients.embeddings import EMBEDDING_DIMENSIONS, MODELS, LocalEmbedder
from curio.settings import Settings

_HEIST_A = (
    "A crew of expert thieves plans an elaborate robbery of a heavily guarded casino vault, "
    "but double-crosses and a relentless detective threaten to unravel the perfect score."
)
_HEIST_B = (
    "A charismatic mastermind assembles a team of specialists to break into a high-security "
    "bank and steal a fortune, racing the police and betrayal inside the group."
)
_KIDS_MUSICAL = (
    "A cheerful animated musical for children about a singing talking snowman and a young "
    "princess who learn about friendship, with lots of catchy songs and silly sidekicks."
)
_XMAS_COMEDY = (
    "A warm, funny holiday comedy about a family whose chaotic Christmas Eve gathering goes "
    "hilariously wrong, with festive decorations, snowy lights and a heartfelt ending."
)
_WAR_DRAMA = (
    "A grim and harrowing war drama following a platoon of soldiers on the frontline during a "
    "brutal winter offensive, facing loss, fear and moral compromise."
)


async def test_real_model_ranks_paraphrases_and_matching_queries_higher():
    settings = Settings(_env_file=None, database_url="postgresql://unused")
    embedder = LocalEmbedder(
        MODELS[settings.embedding_model],
        cache_dir=settings.embedding_cache_dir,
        threads=settings.embedding_threads,
    )
    docs = np.array(
        await embedder.embed_documents(
            [_HEIST_A, _HEIST_B, _KIDS_MUSICAL, _XMAS_COMEDY, _WAR_DRAMA]
        )
    )
    query = np.array((await embedder.embed_queries(["cozy christmas comedy"]))[0])

    assert docs.shape == (5, EMBEDDING_DIMENSIONS)
    assert np.allclose(np.linalg.norm(docs, axis=1), 1.0, atol=1e-4)
    assert docs[0] @ docs[1] > docs[0] @ docs[2]  # paraphrase above unrelated
    assert query @ docs[3] > query @ docs[4]  # query finds the Christmas comedy, not the war
