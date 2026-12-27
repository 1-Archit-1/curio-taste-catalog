import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from alembic import command
from sqlalchemy.engine import make_url

from curio.recipes import blank_recipe
from tests.integration.conftest import ALEMBIC_INI, make_alembic_config


@pytest.fixture
def empty_database_url(database_url: str) -> Iterator[str]:
    """A fresh, empty database on the same server, dropped afterwards."""
    name = f"curio_migrate_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        yield make_url(database_url).set(database=name).render_as_string(hide_password=False)
    finally:
        with psycopg.connect(database_url, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def test_migrations_apply_to_empty_database_and_are_idempotent(empty_database_url):
    cfg = make_alembic_config(empty_database_url)

    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")
    command.check(cfg)

    with psycopg.connect(empty_database_url) as conn:
        versions = [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")]
        has_vector = conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()
    assert versions == ["0015"]
    assert has_vector is not None


def test_latest_migration_downgrades_and_upgrades_cleanly(empty_database_url):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0003")
    with psycopg.connect(empty_database_url) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
            )
        }
        key_columns = {
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'user_api_keys'"
            )
        }
    assert tables.isdisjoint({"jobs", "runs", "run_events", "served_titles"})
    assert not key_columns & {"paused_reason", "paused_at"}
    command.upgrade(cfg, "head")
    command.check(cfg)


def _insert_user(conn: psycopg.Connection) -> uuid.UUID:
    row = conn.execute(
        "INSERT INTO users (username, addon_token) VALUES ('mig_user', 'mig_token') RETURNING id"
    ).fetchone()
    assert row is not None
    return row[0]


def test_sources_migration_enforces_ownership_and_downgrades_cleanly(empty_database_url):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "head")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        user_id = _insert_user(conn)
        insert_source = (
            "INSERT INTO sources (kind, owner_user_id, external_key, label) "
            "VALUES (%s, %s, %s, 'x')"
        )
        # Public sources have no owner, and two of them cannot share a key (NULLs not distinct).
        conn.execute(insert_source, ("lb_diary_rss", None, "alice"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(insert_source, ("lb_diary_rss", None, "alice"))
        # Owned sources need an owner, and public ones must not have one.
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(insert_source, ("lb_profile_csv", None, "profile"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(insert_source, ("lb_diary_rss", user_id, "bob"))
        conn.execute(insert_source, ("lb_profile_csv", user_id, "profile"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(insert_source, ("lb_profile_csv", user_id, "profile"))
        conn.execute(
            "INSERT INTO jobs (user_id, job_kind) VALUES (%s, 'lb_import')",
            (user_id,),
        )
        conn.execute(
            "INSERT INTO jobs (user_id, job_kind) VALUES (%s, 'regenerate')",
            (user_id,),
        )
    command.downgrade(cfg, "0004")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
            )
        }
        history_columns = {
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'watch_history'"
            )
        }
        kinds = [r[0] for r in conn.execute("SELECT job_kind FROM jobs")]
        assert tables.isdisjoint({"sources", "user_sources", "source_items", "source_uploads"})
        assert "source_id" not in history_columns
        assert kinds == ["regenerate"]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO jobs (user_id, job_kind) SELECT id, 'lb_import' FROM users")
    command.upgrade(cfg, "head")
    command.check(cfg)


def test_simkl_migration_constrains_new_values_and_downgrades_with_simkl_rows(
    empty_database_url,
):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "head")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        user_id = _insert_user(conn)
        insert_source = (
            "INSERT INTO sources (kind, owner_user_id, external_key, label) "
            "VALUES (%s, %s, %s, 'x') RETURNING id"
        )
        # A Simkl source belongs to its user, like an export.
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(insert_source, ("simkl", None, "account"))
        simkl_id = conn.execute(insert_source, ("simkl", user_id, "account")).fetchone()[0]
        lb_id = conn.execute(insert_source, ("lb_profile_csv", user_id, "profile")).fetchone()[0]
        conn.execute(
            "INSERT INTO media_items (media_type, tmdb_id, name) VALUES ('series', 1, 'S')"
        )
        insert_item = (
            "INSERT INTO source_items (source_id, media_type, tmdb_id, item_kind) "
            "VALUES (%s, 'series', 1, %s)"
        )
        for kind in ("watching", "dropped"):
            conn.execute(insert_item, (simkl_id, kind))
        conn.execute(insert_item, (lb_id, "watched"))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(insert_item, (simkl_id, "plantowatch"))
        # Import issues keep the narrower set: only exports and feeds produce them.
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO import_issues (user_id, source_id, item_kind, raw_title) "
                "VALUES (%s, %s, 'dropped', 't')",
                (user_id, simkl_id),
            )
        conn.execute(
            "INSERT INTO watch_history (user_id, media_type, tmdb_id, status, source_id) "
            "VALUES (%s, 'series', 1, 'dropped', %s)",
            (user_id, simkl_id),
        )
        conn.execute(
            "INSERT INTO simkl_connections (user_id, source_id, access_token_ciphertext, "
            "refresh_token_ciphertext, access_expires_at, scope) "
            "VALUES (%s, %s, '\\x01', '\\x02', now(), 'media:read')",
            (user_id, simkl_id),
        )
        conn.execute(
            "INSERT INTO simkl_revocations (user_id, refresh_token_ciphertext) "
            "VALUES (%s, '\\x03')",
            (user_id,),
        )
        conn.execute(
            "INSERT INTO simkl_oauth_states (state_hash, user_id, session_hash, "
            "code_verifier, expires_at) VALUES ('h', %s, 's', 'v', now())",
            (user_id,),
        )
        for kind in ("simkl_sync", "simkl_revoke", "regenerate"):
            conn.execute("INSERT INTO jobs (user_id, job_kind) VALUES (%s, %s)", (user_id, kind))
        # One active Simkl sync per user, but any number of other jobs.
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO jobs (user_id, job_kind) VALUES (%s, 'simkl_sync')", (user_id,)
            )
        conn.execute("INSERT INTO jobs (user_id, job_kind) VALUES (%s, 'simkl_revoke')", (user_id,))
        for key_type in ("simkl", "tmdb"):
            conn.execute(
                "INSERT INTO key_decrypt_audit (user_id, key_type, reason) VALUES (%s, %s, 'test')",
                (user_id, key_type),
            )
        # The key table itself still only holds pasted keys.
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO user_api_keys (user_id, key_type, encrypted_key, last4) "
                "VALUES (%s, 'simkl', '\\x01', 'abcd')",
                (user_id,),
            )
        # One connection per user, and one per source.
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO simkl_connections (user_id, source_id, access_token_ciphertext, "
                "refresh_token_ciphertext, access_expires_at, scope) "
                "VALUES (%s, %s, '\\x01', '\\x02', now(), 'media:read')",
                (user_id, simkl_id),
            )
    command.downgrade(cfg, "0005")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
            )
        }
        assert tables.isdisjoint({"simkl_connections", "simkl_revocations", "simkl_oauth_states"})
        assert [r[0] for r in conn.execute("SELECT kind FROM sources")] == ["lb_profile_csv"]
        assert [r[0] for r in conn.execute("SELECT item_kind FROM source_items")] == ["watched"]
        assert conn.execute("SELECT count(*) FROM watch_history").fetchone()[0] == 0
        assert [r[0] for r in conn.execute("SELECT job_kind FROM jobs")] == ["regenerate"]
        assert [r[0] for r in conn.execute("SELECT key_type FROM key_decrypt_audit")] == ["tmdb"]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO jobs (user_id, job_kind) SELECT id, 'simkl_sync' FROM users")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO sources (kind, owner_user_id, external_key, label) "
                "SELECT 'simkl', id, 'account', 'x' FROM users"
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO key_decrypt_audit (user_id, key_type, reason) "
                "SELECT id, 'simkl', 'x' FROM users"
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO source_items (source_id, media_type, tmdb_id, item_kind) "
                "SELECT id, 'series', 1, 'dropped' FROM sources"
            )
    command.upgrade(cfg, "head")
    command.check(cfg)


def test_job_queue_hardening_migration_applies_and_downgrades_cleanly(empty_database_url):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "head")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        user_id = _insert_user(conn)
        indexes = {
            r[0]
            for r in conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        }
        user_columns = {
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'users'"
            )
        }
        assert "uq_jobs_active_lb_import" in indexes
        assert "idx_runs_user_started" not in indexes
        assert "idx_run_events_user_id" not in indexes
        assert "jobs_paused_reason" not in user_columns

        # Partial unique index allows one active lb_import per user, then another once finished.
        conn.execute(
            "INSERT INTO jobs (user_id, job_kind) VALUES (%s, 'lb_import')",
            (user_id,),
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO jobs (user_id, job_kind) VALUES (%s, 'lb_import')",
                (user_id,),
            )
        conn.execute(
            "UPDATE jobs SET status = 'succeeded' WHERE user_id = %s AND job_kind = 'lb_import'",
            (user_id,),
        )
        conn.execute(
            "INSERT INTO jobs (user_id, job_kind) VALUES (%s, 'lb_import')",
            (user_id,),
        )

    command.downgrade(cfg, "0006")
    with psycopg.connect(empty_database_url) as conn:
        indexes = {
            r[0]
            for r in conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        }
        user_columns = {
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'users'"
            )
        }
        assert "uq_jobs_active_lb_import" not in indexes
        assert "idx_runs_user_started" in indexes
        assert "idx_run_events_user_id" in indexes
        assert "jobs_paused_reason" in user_columns

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_connector_fixes_migration_applies_and_downgrades_cleanly(empty_database_url):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "head")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        user_id = _insert_user(conn)
        simkl_id = conn.execute(
            "INSERT INTO sources (kind, owner_user_id, external_key, label) "
            "VALUES ('simkl', %s, 'account', 'Simkl') RETURNING id",
            (user_id,),
        ).fetchone()[0]
        grant_id = conn.execute(
            "INSERT INTO simkl_connections (user_id, source_id, access_token_ciphertext, "
            "refresh_token_ciphertext, access_expires_at, scope) "
            "VALUES (%s, %s, '\\x01', '\\x02', now(), 'media:read') RETURNING grant_id",
            (user_id, simkl_id),
        ).fetchone()[0]
        assert isinstance(grant_id, uuid.UUID)

        lb_id = conn.execute(
            "INSERT INTO sources (kind, owner_user_id, external_key, label) "
            "VALUES ('lb_profile_csv', %s, 'profile', 'LB') RETURNING id",
            (user_id,),
        ).fetchone()[0]
        # Import issues enforce uniqueness across (user, source, item_kind, raw_title, raw_year),
        # treating NULL raw_year as distinct-not-equal (NULLs not distinct).
        insert_issue = (
            "INSERT INTO import_issues (user_id, source_id, item_kind, raw_title, raw_year) "
            "VALUES (%s, %s, 'watched', 'Untitled', NULL)"
        )
        conn.execute(insert_issue, (user_id, lb_id))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(insert_issue, (user_id, lb_id))

    command.downgrade(cfg, "0007")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        simkl_columns = {
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'simkl_connections'"
            )
        }
        assert "grant_id" not in simkl_columns
        # Without the constraint, duplicate NULL-year rows are no longer rejected at DB level.
        conn.execute(
            "INSERT INTO import_issues (user_id, source_id, item_kind, raw_title, raw_year) "
            "SELECT user_id, source_id, item_kind, raw_title, raw_year FROM import_issues LIMIT 1"
        )
        conn.execute("DELETE FROM import_issues")

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_concurrent_runs_apply_each_migration_once(empty_database_url):
    env = {**os.environ, "DATABASE_URL": empty_database_url}

    def run_upgrade(_: int) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), "upgrade", "head"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run_upgrade, range(4)))

    with psycopg.connect(empty_database_url) as conn:
        versions = [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")]
    assert versions == ["0015"]


def test_source_priorities_migration_applies_and_downgrades_cleanly(empty_database_url):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "head")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        user_id = _insert_user(conn)
        source_id = conn.execute(
            "INSERT INTO sources (kind, owner_user_id, external_key, label) "
            "VALUES ('lb_profile_csv', %s, 'profile', 'LB') RETURNING id",
            (user_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO user_sources (user_id, source_id, role) VALUES (%s, %s, 'self')",
            (user_id, source_id),
        )
        indexes = {
            r[0]
            for r in conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        }
        assert "idx_user_source_priorities_user_scope" in indexes

        conn.execute(
            "INSERT INTO user_source_priorities (user_id, scope, source_id, priority) "
            "VALUES (%s, 'movie', %s, 0)",
            (user_id, source_id),
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO user_source_priorities (user_id, scope, source_id, priority) "
                "VALUES (%s, 'anime', %s, 0)",
                (user_id, source_id),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO user_source_priorities (user_id, scope, source_id, priority) "
                "VALUES (%s, 'series', %s, -1)",
                (user_id, source_id),
            )

        # Deleting the user_source subscription cascades to user_source_priorities.
        conn.execute(
            "DELETE FROM user_sources WHERE user_id = %s AND source_id = %s",
            (user_id, source_id),
        )
        remaining = conn.execute(
            "SELECT count(*) FROM user_source_priorities WHERE user_id = %s",
            (user_id,),
        ).fetchone()[0]
        assert remaining == 0

    command.downgrade(cfg, "0008")
    with psycopg.connect(empty_database_url) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
            )
        }
        indexes = {
            r[0]
            for r in conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        }
        assert "user_source_priorities" not in tables
        assert "idx_user_source_priorities_user_scope" not in indexes

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_local_embeddings_migration_clears_vectors_and_adds_embedding_model(empty_database_url):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "0009")
    gemini_vector = "[" + ",".join(["0.1"] * 768) + "]"
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO media_items (media_type, tmdb_id, name, embedding) "
            "VALUES ('movie', 603, 'The Matrix', %s::vector), ('movie', 604, 'Other', NULL)",
            (gemini_vector,),
        )

    command.upgrade(cfg, "0010")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT tmdb_id, name, embedding, embedding_model FROM media_items ORDER BY tmdb_id"
        ).fetchall()
        assert rows == [(603, "The Matrix", None, None), (604, "Other", None, None)]
        conn.execute(
            "UPDATE media_items SET embedding = %s::vector, "
            "embedding_model = 'embeddinggemma-300m/text-v1' WHERE tmdb_id = 603",
            (gemini_vector,),
        )

    command.downgrade(cfg, "0009")
    with psycopg.connect(empty_database_url) as conn:
        columns = {
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'media_items'"
            )
        }
        embedded = conn.execute(
            "SELECT count(*) FROM media_items WHERE embedding IS NOT NULL"
        ).fetchone()[0]
    assert "embedding_model" not in columns
    assert embedded == 0  # local vectors aren't left behind for the old code to misread

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_pick_list_role_migration_renames_candidates_and_downgrades_cleanly(empty_database_url):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "0010")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        user_id = _insert_user(conn)
        source_id = conn.execute(
            "INSERT INTO sources (kind, owner_user_id, external_key, label) "
            "VALUES ('lb_list_csv', %s, 'list', 'List') RETURNING id",
            (user_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO user_sources (user_id, source_id, role) VALUES (%s, %s, 'candidates')",
            (user_id, source_id),
        )
        conn.execute(
            "INSERT INTO jobs (user_id, job_kind, payload) VALUES "
            '(%s, \'lb_import\', \'{"upload_id": "u", "role": "candidates"}\')',
            (user_id,),
        )

    command.upgrade(cfg, "0011")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        assert conn.execute("SELECT role FROM user_sources").fetchone()[0] == "pick_list"
        assert conn.execute("SELECT payload->>'role' FROM jobs").fetchone()[0] == "pick_list"
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE user_sources SET role = 'candidates'")

    command.downgrade(cfg, "0010")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        assert conn.execute("SELECT role FROM user_sources").fetchone()[0] == "candidates"
        assert conn.execute("SELECT payload->>'role' FROM jobs").fetchone()[0] == "candidates"

    command.upgrade(cfg, "head")
    command.check(cfg)


_CATALOG_NAMES_SQL = """
    SELECT c.relname, con.conname
    FROM pg_constraint con JOIN pg_class c ON c.oid = con.conrelid
    WHERE c.relname = ANY(%(tables)s)
    UNION ALL
    SELECT tablename, indexname FROM pg_indexes WHERE tablename = ANY(%(tables)s)
"""


def _catalog_names(conn, tables):
    return set(conn.execute(_CATALOG_NAMES_SQL, {"tables": tables}).fetchall())


def test_catalog_terms_migration_renames_tables_keeps_data_and_downgrades(empty_database_url):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "0011")
    old_tables = ["presets", "slots", "catalog_candidates"]
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        old_names = _catalog_names(conn, old_tables)
        user_id = _insert_user(conn)
        preset_id = conn.execute(
            "INSERT INTO presets (user_id, name, media_type) VALUES (%s, 'Noir', 'movie') "
            "RETURNING id",
            (user_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO slots (user_id, slot_id, media_type, preset_id) "
            "VALUES (%s, 'curio_movie_1', 'movie', %s)",
            (user_id, preset_id),
        )
        conn.execute("INSERT INTO media_items (media_type, tmdb_id, name) VALUES ('movie', 1, 'A')")
        conn.execute(
            "INSERT INTO catalog_candidates (user_id, preset_id, media_type, tmdb_id, position) "
            "VALUES (%s, %s, 'movie', 1, 7)",
            (user_id, preset_id),
        )

    command.upgrade(cfg, "0012")
    new_tables = ["catalog_presets", "catalog_slots", "preset_titles"]
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        assert _catalog_names(conn, new_tables) == {
            ("catalog_presets", "catalog_presets_pkey"),
            ("catalog_presets", "catalog_presets_user_id_fkey"),
            ("catalog_presets", "catalog_presets_media_type_check"),
            ("catalog_presets", "catalog_presets_min_rating_check"),
            ("catalog_slots", "catalog_slots_pkey"),
            ("catalog_slots", "catalog_slots_user_id_fkey"),
            ("catalog_slots", "catalog_slots_slot_id_check"),
            ("catalog_slots", "catalog_slots_media_type_check"),
            ("catalog_slots", "fk_catalog_slots_user_preset"),
            ("preset_titles", "preset_titles_pkey"),
            ("preset_titles", "fk_preset_titles_user_preset"),
            ("preset_titles", "fk_preset_titles_media_item"),
            ("preset_titles", "idx_preset_titles_preset_rank"),
        }
        assert _catalog_names(conn, old_tables) == set()
        assert conn.execute(
            "SELECT p.name, s.slot_id, t.rank FROM catalog_presets p "
            "JOIN catalog_slots s ON s.preset_id = p.id "
            "JOIN preset_titles t ON t.preset_id = p.id"
        ).fetchall() == [("Noir", "curio_movie_1", 7)]
        # Foreign keys still point at the renamed table.
        conn.execute("DELETE FROM catalog_presets")
        assert conn.execute("SELECT count(*) FROM preset_titles").fetchone()[0] == 0
        assert conn.execute("SELECT preset_id FROM catalog_slots").fetchone()[0] is None
        conn.execute(
            "INSERT INTO catalog_presets (user_id, id, name, media_type) "
            "VALUES (%s, %s, 'Noir', 'movie')",
            (user_id, preset_id),
        )

    command.downgrade(cfg, "0011")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        assert _catalog_names(conn, old_tables) == old_names
        assert conn.execute("SELECT name FROM presets").fetchone()[0] == "Noir"

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_preset_recipes_migration_renames_prompt_backfills_recipes_and_downgrades(
    empty_database_url,
):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "0012")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        user_id = _insert_user(conn)
        for name, criteria in (
            ("Blank", None),
            ("Spaces", "   "),
            ("Prompt", " christmas shows "),
            ("Long", "x" * 400),
        ):
            conn.execute(
                "INSERT INTO catalog_presets (user_id, name, media_type, criteria) "
                "VALUES (%s, %s, 'movie', %s)",
                (user_id, name, criteria),
            )
        source_id = conn.execute(
            "INSERT INTO sources (kind, owner_user_id, external_key, label) "
            "VALUES ('lb_list_csv', %s, 'list', 'List') RETURNING id",
            (user_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO user_sources (user_id, source_id, role) VALUES (%s, %s, 'pick_list')",
            (user_id, source_id),
        )
    command.upgrade(cfg, "0013")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        rows = {
            r[0]: r[1:]
            for r in conn.execute(
                "SELECT name, prompt, recipe, recipe_status, recipe_edited FROM catalog_presets"
            )
        }
        blank = blank_recipe().model_dump(mode="json")
        assert rows["Blank"] == (None, blank, "ready", False)
        assert rows["Spaces"] == (None, blank, "ready", False)
        assert rows["Prompt"] == ("christmas shows", None, None, False)
        assert rows["Long"] == ("x" * 300, None, None, False)
        # The link clears when the user unsubscribes.
        conn.execute(
            "UPDATE catalog_presets SET pick_list_source_id = %s WHERE name = 'Prompt'",
            (source_id,),
        )
        conn.execute("DELETE FROM user_sources")
        assert (
            conn.execute(
                "SELECT pick_list_source_id FROM catalog_presets WHERE name = 'Prompt'"
            ).fetchone()[0]
            is None
        )
        # Only the user's own subscriptions can be linked.
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute("UPDATE catalog_presets SET pick_list_source_id = %s", (source_id,))
    command.downgrade(cfg, "0012")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        columns = {
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'catalog_presets'"
            )
        }
        assert "criteria" in columns
        assert columns.isdisjoint(
            {
                "prompt",
                "recipe",
                "recipe_status",
                "recipe_error",
                "recipe_edited",
                "pick_list_source_id",
            }
        )
        assert (
            conn.execute("SELECT criteria FROM catalog_presets WHERE name = 'Prompt'").fetchone()[0]
            == "christmas shows"
        )
    command.upgrade(cfg, "head")
    command.check(cfg)


def test_llm_usage_migration_adds_model_and_usage_and_downgrades(empty_database_url):
    cfg = make_alembic_config(empty_database_url)
    command.upgrade(cfg, "0014")
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        user_id = _insert_user(conn)
        conn.execute("UPDATE users SET llm_model = 'gemini-x' WHERE id = %s", (user_id,))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE users SET llm_model = '' WHERE id = %s", (user_id,))
        conn.execute(
            "INSERT INTO llm_usage (user_id, job_kind, provider, model, input_tokens, "
            "output_tokens) VALUES (%s, 'compile', 'gemini', 'm', 10, 2)",
            (user_id,),
        )
    command.downgrade(cfg, "0013")
    with psycopg.connect(empty_database_url) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
            )
        }
        user_columns = {
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'users'"
            )
        }
    assert "llm_usage" not in tables
    assert "llm_model" not in user_columns
    command.upgrade(cfg, "head")
    command.check(cfg)
