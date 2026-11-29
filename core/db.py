"""
Database layer — supports both PostgreSQL (Render/Supabase) and SQLite (local).
If DATABASE_URL env var is set → uses psycopg2 (Postgres).
Otherwise → falls back to SQLite for local development.
"""
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Optional

import yaml

logger = logging.getLogger(__name__)

_config = None

def _load_config() -> dict:
    global _config
    if _config is None:
        cfg_path = os.path.join(os.path.dirname(__file__), "..", "config.yaml")
        with open(cfg_path) as f:
            _config = yaml.safe_load(f)
    return _config

def db_path() -> str:
    return _load_config()["paths"]["db"]

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── Connection layer ──────────────────────────────────────────────────────────
# Wraps both backends behind an identical interface:
#   with connect() as conn:
#       row  = conn.execute(sql, params).fetchone()   # dict or None
#       rows = conn.execute(sql, params).fetchall()   # list[dict]
#       conn.execute(sql, params).rowcount            # int
# Named params use :name style (auto-converted for psycopg2).
# Positional params use ? style (auto-converted for psycopg2).

_USE_PG = bool(os.environ.get("DATABASE_URL"))


class _Row(dict):
    """Dict subclass that also supports row[0] (for COUNT(*) queries)."""
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class _PgCursor:
    def __init__(self, cur):
        self._cur = cur

    def fetchone(self):
        row = self._cur.fetchone()
        return _Row(row) if row else None

    def fetchall(self):
        return [_Row(r) for r in (self._cur.fetchall() or [])]

    @property
    def rowcount(self):
        return self._cur.rowcount


class _PgConn:
    """Wraps a psycopg2 connection to match the sqlite3 interface we use."""

    def __init__(self):
        import psycopg2
        import psycopg2.extras
        import urllib.parse
        # Parse manually so psycopg2 preserves the full username (e.g. postgres.PROJECT_REF)
        url = urllib.parse.urlparse(os.environ["DATABASE_URL"])
        self._conn = psycopg2.connect(
            host=url.hostname,
            port=url.port or 5432,
            dbname=url.path.lstrip("/"),
            user=url.username,
            password=url.password,
            sslmode="require",
            connect_timeout=10,
        )
        self._conn.autocommit = False
        self._RDC = psycopg2.extras.RealDictCursor

    def execute(self, sql: str, params=()) -> _PgCursor:
        # Convert ? → %s and :name → %(name)s
        sql = sql.replace("?", "%s")
        sql = re.sub(r":(\w+)", r"%(\1)s", sql)
        # SQLite-specific SQL → Postgres equivalents
        sql = sql.replace(
            "datetime('now', '-7 days')", "NOW() - INTERVAL '7 days'"
        )
        cur = self._conn.cursor(cursor_factory=self._RDC)
        cur.execute(sql, params if params else None)
        return _PgCursor(cur)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        self.close()


class _SqliteConn:
    """Wraps sqlite3 connection to match the same interface."""

    def __init__(self):
        import sqlite3
        path = db_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def execute(self, sql: str, params=()):
        cur = self._conn.execute(sql, params)
        return _SqliteCursor(cur)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        self.close()


class _SqliteCursor:
    def __init__(self, cur):
        self._cur = cur

    def fetchone(self):
        import sqlite3
        row = self._cur.fetchone()
        return _Row(dict(row)) if row else None

    def fetchall(self):
        rows = self._cur.fetchall()
        return [_Row(dict(r)) for r in rows]

    @property
    def rowcount(self):
        return self._cur.rowcount


def connect():
    return _PgConn() if _USE_PG else _SqliteConn()


# ── Schema init ───────────────────────────────────────────────────────────────

# Approved master-profile bullet changes. Render's disk resets on deploy, so
# edits approved in the app can't be written to master_profile.yaml there;
# they're stored here and applied on top of the YAML at load time.
_PROFILE_EDITS_DDL = """CREATE TABLE IF NOT EXISTS profile_edits (
    id           TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,
    entry_name   TEXT NOT NULL,
    old_text     TEXT,
    new_text     TEXT NOT NULL,
    tags         TEXT,
    source_quote TEXT,
    created_at   TEXT NOT NULL
)"""


def init_db() -> None:
    if _USE_PG:
        _init_pg()
    else:
        _init_sqlite()


def _pg_columns(conn, table: str) -> set[str]:
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = ?", (table,)
    ).fetchall()
    return {r["column_name"] for r in rows}


def _retire_legacy_insights_pg(conn) -> None:
    """The live database was created with an older insights table
    (type/payload columns). CREATE TABLE IF NOT EXISTS leaves it alone, so the
    weekly report's INSERT fails on the missing week_start column. Move the
    old table out of the way (dropped if empty, renamed if it holds rows) so
    the current definition gets created."""
    cols = _pg_columns(conn, "insights")
    if not cols or "week_start" in cols:
        return
    n = conn.execute("SELECT COUNT(*) AS n FROM insights").fetchone()["n"]
    if n:
        conn.execute("ALTER TABLE insights RENAME TO insights_legacy")
        logger.warning("insights: legacy table (%d rows) renamed to insights_legacy", n)
    else:
        conn.execute("DROP TABLE insights")
        logger.warning("insights: dropped empty legacy table")


def _upgrade_scraper_health_pg(conn) -> None:
    """Older live table has failure_count/last_failure instead of
    consecutive_failures. Add the column the code uses and carry the count over."""
    cols = _pg_columns(conn, "scraper_health")
    if "consecutive_failures" in cols:
        return
    conn.execute("ALTER TABLE scraper_health ADD COLUMN consecutive_failures INTEGER DEFAULT 0")
    if "failure_count" in cols:
        conn.execute("UPDATE scraper_health SET consecutive_failures = COALESCE(failure_count, 0)")
    logger.warning("scraper_health: added consecutive_failures column")


def _init_pg() -> None:
    stmts = [
        """CREATE TABLE IF NOT EXISTS companies (
            id             TEXT PRIMARY KEY,
            name           TEXT NOT NULL,
            careers_url    TEXT,
            linkedin_slug  TEXT,
            priority       INTEGER DEFAULT 1,
            active         INTEGER DEFAULT 1,
            blacklisted    INTEGER DEFAULT 0,
            jobs_this_week INTEGER DEFAULT 0,
            created_at     TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS roles (
            id         TEXT PRIMARY KEY,
            title      TEXT NOT NULL,
            keywords   TEXT,
            tags       TEXT,
            active     INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS jobs (
            id               TEXT PRIMARY KEY,
            title            TEXT NOT NULL,
            company          TEXT NOT NULL,
            location         TEXT,
            url              TEXT,
            source_urls      TEXT,
            description      TEXT,
            source           TEXT,
            posted_date      TEXT,
            urgency          TEXT DEFAULT 'active',
            score            FLOAT8 DEFAULT -1,
            score_detail     TEXT,
            tags_matched     TEXT,
            status           TEXT DEFAULT 'new',
            outcome          TEXT DEFAULT 'pending',
            outcome_date     TEXT,
            rejection_reason TEXT,
            follow_up_due    TEXT,
            resume_path      TEXT,
            notes            TEXT,
            is_repost        INTEGER DEFAULT 0,
            original_job_id  TEXT,
            created_at       TEXT NOT NULL,
            updated_at       TEXT NOT NULL,
            scored_at        TEXT,
            short_id         TEXT UNIQUE
        )""",
        "CREATE INDEX IF NOT EXISTS idx_jobs_status  ON jobs(status)",
        "CREATE INDEX IF NOT EXISTS idx_jobs_score   ON jobs(score)",
        "CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company)",
        "CREATE INDEX IF NOT EXISTS idx_jobs_urgency ON jobs(urgency)",
        "CREATE INDEX IF NOT EXISTS idx_jobs_outcome ON jobs(outcome)",
        """CREATE TABLE IF NOT EXISTS page_cache (
            url          TEXT PRIMARY KEY,
            content_hash TEXT NOT NULL,
            last_scraped TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS insights (
            id                      SERIAL PRIMARY KEY,
            week_start              TEXT NOT NULL UNIQUE,
            missing_skills_json     TEXT,
            rejection_count         INTEGER DEFAULT 0,
            interview_count         INTEGER DEFAULT 0,
            offer_count             INTEGER DEFAULT 0,
            response_rate_by_source TEXT,
            llm_summary             TEXT,
            created_at              TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS scraper_health (
            scraper              TEXT PRIMARY KEY,
            last_success         TEXT,
            consecutive_failures INTEGER DEFAULT 0,
            last_error           TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS forage_sims (
            id           TEXT PRIMARY KEY,
            company_slug TEXT NOT NULL,
            company      TEXT NOT NULL,
            title        TEXT NOT NULL,
            url          TEXT NOT NULL UNIQUE,
            duration     TEXT,
            difficulty   TEXT,
            skills       TEXT,
            careers      TEXT,
            completed_at TEXT,
            scraped_at   TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_forage_company ON forage_sims(company_slug)",
        """CREATE TABLE IF NOT EXISTS confirmed_skills (
            id       TEXT PRIMARY KEY,
            skill    TEXT NOT NULL,
            added_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS push_subscriptions (
            endpoint   TEXT PRIMARY KEY,
            p256dh     TEXT NOT NULL,
            auth       TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS ingested_emails (
            message_id   TEXT PRIMARY KEY,
            source       TEXT,
            jobs_found   INTEGER DEFAULT 0,
            processed_at TEXT NOT NULL
        )""",
        _PROFILE_EDITS_DDL,
    ]
    with connect() as conn:
        _retire_legacy_insights_pg(conn)
        for stmt in stmts:
            conn.execute(stmt)
        _upgrade_scraper_health_pg(conn)
        # Supabase exposes every public table over its REST API to anyone
        # holding the anon key (which ships in the PWA bundle). RLS with no
        # policies blocks that; this backend connects as `postgres`, which
        # bypasses RLS, so it's unaffected.
        tables = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
        for row in tables:
            conn.execute(f'ALTER TABLE public."{row["tablename"]}" ENABLE ROW LEVEL SECURITY')


def _init_sqlite() -> None:
    with connect() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS companies (
            id TEXT PRIMARY KEY, name TEXT NOT NULL,
            careers_url TEXT, linkedin_slug TEXT,
            priority INTEGER DEFAULT 1, active INTEGER DEFAULT 1,
            blacklisted INTEGER DEFAULT 0, jobs_this_week INTEGER DEFAULT 0,
            created_at TEXT NOT NULL)""")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS roles (
            id TEXT PRIMARY KEY, title TEXT NOT NULL,
            keywords TEXT, tags TEXT,
            active INTEGER DEFAULT 1, created_at TEXT NOT NULL)""")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, company TEXT NOT NULL,
            location TEXT, url TEXT, source_urls TEXT, description TEXT,
            source TEXT, posted_date TEXT, urgency TEXT DEFAULT 'active',
            score REAL DEFAULT -1, score_detail TEXT, tags_matched TEXT,
            status TEXT DEFAULT 'new', outcome TEXT DEFAULT 'pending',
            outcome_date TEXT, rejection_reason TEXT, follow_up_due TEXT,
            resume_path TEXT, notes TEXT, is_repost INTEGER DEFAULT 0,
            original_job_id TEXT, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, scored_at TEXT)""")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS page_cache (
            url TEXT PRIMARY KEY, content_hash TEXT NOT NULL,
            last_scraped TEXT NOT NULL)""")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            week_start TEXT NOT NULL UNIQUE, missing_skills_json TEXT,
            rejection_count INTEGER DEFAULT 0, interview_count INTEGER DEFAULT 0,
            offer_count INTEGER DEFAULT 0, response_rate_by_source TEXT,
            llm_summary TEXT, created_at TEXT NOT NULL)""")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS scraper_health (
            scraper TEXT PRIMARY KEY, last_success TEXT,
            consecutive_failures INTEGER DEFAULT 0, last_error TEXT)""")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS forage_sims (
            id TEXT PRIMARY KEY, company_slug TEXT NOT NULL, company TEXT NOT NULL,
            title TEXT NOT NULL, url TEXT NOT NULL UNIQUE, duration TEXT, difficulty TEXT,
            skills TEXT, careers TEXT, completed_at TEXT, scraped_at TEXT NOT NULL)""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_forage_company ON forage_sims(company_slug)")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS confirmed_skills (
            id TEXT PRIMARY KEY, skill TEXT NOT NULL, added_at TEXT NOT NULL)""")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL,
            auth TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS ingested_emails (
            message_id TEXT PRIMARY KEY, source TEXT,
            jobs_found INTEGER DEFAULT 0, processed_at TEXT NOT NULL)""")
        conn.execute(_PROFILE_EDITS_DDL)
        for idx in [
            "CREATE INDEX IF NOT EXISTS idx_jobs_status  ON jobs(status)",
            "CREATE INDEX IF NOT EXISTS idx_jobs_score   ON jobs(score)",
            "CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company)",
            "CREATE INDEX IF NOT EXISTS idx_jobs_urgency ON jobs(urgency)",
            "CREATE INDEX IF NOT EXISTS idx_jobs_outcome ON jobs(outcome)",
        ]:
            conn.execute(idx)
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN short_id TEXT")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_short_id ON jobs(short_id)"
            )
        except Exception:
            pass


# ── Companies ─────────────────────────────────────────────────────────────────

def upsert_company(company: dict) -> None:
    with connect() as conn:
        conn.execute("""
            INSERT INTO companies (id, name, careers_url, linkedin_slug, priority, active, created_at)
            VALUES (:id, :name, :careers_url, :linkedin_slug, :priority, :active, :created_at)
            ON CONFLICT(id) DO UPDATE SET
                name          = excluded.name,
                careers_url   = excluded.careers_url,
                linkedin_slug = excluded.linkedin_slug,
                priority      = excluded.priority,
                active        = excluded.active
        """, {
            "id": company["id"],
            "name": company["name"],
            "careers_url": company.get("careers_url", ""),
            "linkedin_slug": company.get("linkedin_slug", ""),
            "priority": company.get("priority", 1),
            "active": int(company.get("active", True)),
            "created_at": now_iso(),
        })

def get_active_companies() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM companies WHERE active=1 AND blacklisted=0 ORDER BY priority DESC"
        ).fetchall()
    return list(rows)

def blacklist_company(name: str) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE companies SET blacklisted=1 WHERE LOWER(name)=LOWER(?)", (name,)
        )
    return cur.rowcount > 0


# ── Roles ─────────────────────────────────────────────────────────────────────

def upsert_role(role: dict) -> None:
    with connect() as conn:
        conn.execute("""
            INSERT INTO roles (id, title, keywords, tags, active, created_at)
            VALUES (:id, :title, :keywords, :tags, :active, :created_at)
            ON CONFLICT(id) DO UPDATE SET
                title    = excluded.title,
                keywords = excluded.keywords,
                tags     = excluded.tags,
                active   = excluded.active
        """, {
            "id": role["id"],
            "title": role["title"],
            "keywords": json.dumps(role.get("keywords", [])),
            "tags": json.dumps(role.get("tags", [])),
            "active": int(role.get("active", True)),
            "created_at": now_iso(),
        })

def get_active_roles() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM roles WHERE active=1").fetchall()
    return list(rows)


# ── Jobs ──────────────────────────────────────────────────────────────────────

def job_exists(job_id: str) -> bool:
    with connect() as conn:
        row = conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone()
    return row is not None

def upsert_job(job: dict) -> None:
    from core.short_id import generate as _gen_short_id
    ts = now_iso()
    with connect() as conn:
        if not job.get("short_id"):
            try:
                job["short_id"] = _gen_short_id(job, conn)
            except Exception:
                job["short_id"] = None
        conn.execute("""
            INSERT INTO jobs (
                id, title, company, location, url, source_urls, description,
                source, posted_date, urgency, score, score_detail, tags_matched,
                status, is_repost, original_job_id, short_id, created_at, updated_at
            ) VALUES (
                :id, :title, :company, :location, :url, :source_urls, :description,
                :source, :posted_date, :urgency, :score, :score_detail, :tags_matched,
                :status, :is_repost, :original_job_id, :short_id, :created_at, :updated_at
            )
            ON CONFLICT(id) DO UPDATE SET
                source_urls = excluded.source_urls,
                urgency     = excluded.urgency,
                updated_at  = excluded.updated_at
        """, {
            "id": job["id"],
            "title": job["title"],
            "company": job["company"],
            "location": job.get("location", ""),
            "url": job.get("url", ""),
            "source_urls": json.dumps(job.get("source_urls", [job.get("url", "")])),
            "description": job.get("description", ""),
            "source": job.get("source", ""),
            "posted_date": job.get("posted_date", ""),
            "urgency": job.get("urgency", "active"),
            "score": job.get("score", -1),
            "score_detail": json.dumps(job.get("score_detail", {})),
            "tags_matched": json.dumps(job.get("tags_matched", [])),
            "status": job.get("status", "new"),
            "is_repost": int(job.get("is_repost", False)),
            "original_job_id": job.get("original_job_id"),
            "short_id": job.get("short_id"),
            "created_at": ts,
            "updated_at": ts,
        })

def get_job(job_id: str) -> Optional[dict]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            row = conn.execute(
                "SELECT * FROM jobs WHERE UPPER(short_id)=UPPER(?)", (job_id,)
            ).fetchone()
    return dict(row) if row else None

def _resolve_id(job_id: str, conn) -> str:
    row = conn.execute("SELECT id FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row:
        return job_id
    row = conn.execute(
        "SELECT id FROM jobs WHERE UPPER(short_id)=UPPER(?)", (job_id,)
    ).fetchone()
    return row["id"] if row else job_id

def get_jobs(status: Optional[str] = None, min_score: float = 0.0,
             urgency: Optional[str] = None, outcome: Optional[str] = None,
             limit: int = 100) -> list[dict]:
    query = "SELECT * FROM jobs WHERE score >= ?"
    params: list = [min_score]
    if status:
        query += " AND status=?"
        params.append(status)
    if urgency:
        query += " AND urgency=?"
        params.append(urgency)
    if outcome:
        query += " AND outcome=?"
        params.append(outcome)
    # Recency, not score — this feeds the Jobs tab, and a job's fit score
    # (or -1 while unscored) shouldn't determine whether a freshly imported
    # job is even visible. Score is still shown per-card for triage.
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]

def update_job_status(job_id: str, status: str) -> None:
    with connect() as conn:
        real_id = _resolve_id(job_id, conn)
        conn.execute(
            "UPDATE jobs SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), real_id)
        )

def update_job_outcome(job_id: str, outcome: str,
                       rejection_reason: Optional[str] = None) -> None:
    with connect() as conn:
        real_id = _resolve_id(job_id, conn)
        conn.execute("""
            UPDATE jobs SET outcome=?, outcome_date=?, rejection_reason=?, updated_at=?
            WHERE id=?
        """, (outcome, now_iso(), rejection_reason, now_iso(), real_id))

def set_follow_up_due(job_id: str, due_iso: str) -> None:
    with connect() as conn:
        real_id = _resolve_id(job_id, conn)
        conn.execute(
            "UPDATE jobs SET follow_up_due=?, updated_at=? WHERE id=?",
            (due_iso, now_iso(), real_id)
        )

def update_job_score(job_id: str, score: float, score_detail: dict,
                     tags_matched: list) -> None:
    with connect() as conn:
        conn.execute("""
            UPDATE jobs SET score=?, score_detail=?, tags_matched=?,
                            scored_at=?, updated_at=?
            WHERE id=?
        """, (score, json.dumps(score_detail), json.dumps(tags_matched),
              now_iso(), now_iso(), job_id))

def update_job_description(job_id: str, description: str) -> None:
    """Replace a job's description (e.g. the full posting pasted over an
    email-alert snippet) and mark it for rescoring."""
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET description=?, score=-1, scored_at=NULL, updated_at=? WHERE id=?",
            (description, now_iso(), _resolve_id(job_id, conn)),
        )

def set_resume_path(job_id: str, path: str) -> None:
    with connect() as conn:
        real_id = _resolve_id(job_id, conn)
        conn.execute(
            "UPDATE jobs SET resume_path=?, updated_at=? WHERE id=?",
            (path, now_iso(), real_id)
        )

def append_note(job_id: str, note: str) -> None:
    with connect() as conn:
        real_id = _resolve_id(job_id, conn)
        existing = conn.execute(
            "SELECT notes FROM jobs WHERE id=?", (real_id,)
        ).fetchone()
        current = (existing["notes"] or "") if existing else ""
        updated = f"{current}\n[{now_iso()[:10]}] {note}".strip()
        conn.execute(
            "UPDATE jobs SET notes=?, updated_at=? WHERE id=?",
            (updated, now_iso(), real_id)
        )

def get_unscored_jobs() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE score=-1 AND status != 'expired'"
        ).fetchall()
    return [dict(r) for r in rows]

def mark_expired(job_id: str) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET status='expired', updated_at=? WHERE id=?",
            (now_iso(), job_id)
        )


# ── Page cache ────────────────────────────────────────────────────────────────

def get_cached_hash(url: str) -> Optional[str]:
    with connect() as conn:
        row = conn.execute(
            "SELECT content_hash FROM page_cache WHERE url=?", (url,)
        ).fetchone()
    return row["content_hash"] if row else None

def set_cached_hash(url: str, content_hash: str) -> None:
    with connect() as conn:
        conn.execute("""
            INSERT INTO page_cache (url, content_hash, last_scraped)
            VALUES (?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
                content_hash = excluded.content_hash,
                last_scraped = excluded.last_scraped
        """, (url, content_hash, now_iso()))


# ── Scraper health ────────────────────────────────────────────────────────────

def record_scraper_success(scraper: str) -> None:
    with connect() as conn:
        conn.execute("""
            INSERT INTO scraper_health (scraper, last_success, consecutive_failures)
            VALUES (?, ?, 0)
            ON CONFLICT(scraper) DO UPDATE SET
                last_success         = excluded.last_success,
                consecutive_failures = 0,
                last_error           = NULL
        """, (scraper, now_iso()))

def record_scraper_failure(scraper: str, error: str) -> int:
    with connect() as conn:
        conn.execute("""
            INSERT INTO scraper_health (scraper, consecutive_failures, last_error)
            VALUES (?, 1, ?)
            ON CONFLICT(scraper) DO UPDATE SET
                consecutive_failures = scraper_health.consecutive_failures + 1,
                last_error           = excluded.last_error
        """, (scraper, error))
        row = conn.execute(
            "SELECT consecutive_failures FROM scraper_health WHERE scraper=?",
            (scraper,)
        ).fetchone()
    return row["consecutive_failures"] if row else 1

def get_scraper_health() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM scraper_health").fetchall()
    return [dict(r) for r in rows]


# ── Stats ─────────────────────────────────────────────────────────────────────

def get_stats() -> dict:
    with connect() as conn:
        total      = conn.execute("SELECT COUNT(*) FROM jobs WHERE status != 'expired'").fetchone()[0]
        new        = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='new'").fetchone()[0]
        applied    = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='applied'").fetchone()[0]
        interviews = conn.execute("SELECT COUNT(*) FROM jobs WHERE outcome='interview'").fetchone()[0]
        offers     = conn.execute("SELECT COUNT(*) FROM jobs WHERE outcome='offer'").fetchone()[0]
        rejected   = conn.execute("SELECT COUNT(*) FROM jobs WHERE outcome='rejected'").fetchone()[0]
        ghosted    = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='ghosted'").fetchone()[0]
        unscored   = conn.execute("SELECT COUNT(*) FROM jobs WHERE score=-1").fetchone()[0]
    return {
        "total": total, "new": new, "applied": applied,
        "interview": interviews, "offer": offers,
        "rejected": rejected, "ghosted": ghosted,
        "unscored": unscored,
    }


# ── Insights ──────────────────────────────────────────────────────────────────

def upsert_insight(data: dict) -> None:
    with connect() as conn:
        conn.execute("""
            INSERT INTO insights (
                week_start, missing_skills_json, rejection_count,
                interview_count, offer_count, response_rate_by_source,
                llm_summary, created_at
            ) VALUES (
                :week_start, :missing_skills_json, :rejection_count,
                :interview_count, :offer_count, :response_rate_by_source,
                :llm_summary, :created_at
            )
            ON CONFLICT(week_start) DO UPDATE SET
                missing_skills_json     = excluded.missing_skills_json,
                rejection_count         = excluded.rejection_count,
                interview_count         = excluded.interview_count,
                offer_count             = excluded.offer_count,
                response_rate_by_source = excluded.response_rate_by_source,
                llm_summary             = excluded.llm_summary
        """, {
            "week_start": data["week_start"],
            "missing_skills_json": data.get("missing_skills_json", "{}"),
            "rejection_count": data.get("rejection_count", 0),
            "interview_count": data.get("interview_count", 0),
            "offer_count": data.get("offer_count", 0),
            "response_rate_by_source": data.get("response_rate_by_source", "{}"),
            "llm_summary": data.get("llm_summary", ""),
            "created_at": now_iso(),
        })

def flag_all_for_rescore() -> int:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE jobs SET score=-1, scored_at=NULL, updated_at=? "
            "WHERE status IN ('new') AND urgency != 'stale'",
            (now_iso(),)
        )
    return cur.rowcount

def get_jobs_for_auto_ghost() -> list[dict]:
    # follow_up_due is an ISO-8601 TEXT column, so compare it with an ISO
    # string in the same format. (Comparing it with NOW() - INTERVAL fails
    # on Postgres: text < timestamptz has no operator.)
    from datetime import datetime, timedelta, timezone
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM jobs
            WHERE status = 'applied'
              AND outcome = 'pending'
              AND follow_up_due IS NOT NULL
              AND follow_up_due < ?
        """, (cutoff,)).fetchall()
    return [dict(r) for r in rows]


# ── Forage simulations ────────────────────────────────────────────────────────

_COMPANY_SUFFIXES = re.compile(
    r"\b(inc|incorporated|llc|ltd|limited|corp|corporation|co|company|"
    r"group|plc|pvt|private|holdings)\b",
    re.IGNORECASE,
)

def normalize_company(s: str) -> str:
    """Pure-alnum lowercase form, with common corporate suffixes stripped, used
    to match a job's company name against Forage's hyphenated company slugs
    regardless of spacing/punctuation/legal-suffix differences."""
    s = _COMPANY_SUFFIXES.sub(" ", s or "")
    return re.sub(r"[^a-z0-9]", "", s.lower())


def forage_sim_exists(url: str) -> bool:
    with connect() as conn:
        row = conn.execute("SELECT 1 FROM forage_sims WHERE url=?", (url,)).fetchone()
    return row is not None


def upsert_forage_sim(sim: dict) -> None:
    with connect() as conn:
        conn.execute("""
            INSERT INTO forage_sims (
                id, company_slug, company, title, url, duration, difficulty,
                skills, careers, scraped_at
            ) VALUES (
                :id, :company_slug, :company, :title, :url, :duration, :difficulty,
                :skills, :careers, :scraped_at
            )
            ON CONFLICT(url) DO UPDATE SET
                company_slug = excluded.company_slug,
                company      = excluded.company,
                title        = excluded.title,
                duration     = excluded.duration,
                difficulty   = excluded.difficulty,
                skills       = excluded.skills,
                careers      = excluded.careers,
                scraped_at   = excluded.scraped_at
        """, {
            "id": sim["id"],
            "company_slug": sim["company_slug"],
            "company": sim["company"],
            "title": sim["title"],
            "url": sim["url"],
            "duration": sim.get("duration", ""),
            "difficulty": sim.get("difficulty", ""),
            "skills": json.dumps(sim.get("skills", [])),
            "careers": json.dumps(sim.get("careers", [])),
            "scraped_at": now_iso(),
        })


def get_forage_sims(company_slug: Optional[str] = None, completed_only: bool = False) -> list[dict]:
    query = "SELECT * FROM forage_sims WHERE 1=1"
    params: list = []
    if company_slug:
        query += " AND company_slug=?"
        params.append(company_slug)
    if completed_only:
        query += " AND completed_at IS NOT NULL"
    query += " ORDER BY company, title"
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def get_forage_sim(sim_id: str) -> Optional[dict]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM forage_sims WHERE id=?", (sim_id,)).fetchone()
    return dict(row) if row else None


def set_forage_sim_completed(sim_id: str, completed: bool) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE forage_sims SET completed_at=? WHERE id=?",
            (now_iso() if completed else None, sim_id)
        )
    return cur.rowcount > 0


def find_completed_forage_sim(company: str) -> Optional[dict]:
    """Strict(ish) match — used to auto-include a cert on the resume. Matches
    if the job's company equals the sim's company slug, or contains it whole
    (e.g. "Goldman Sachs India" contains "Goldman Sachs") — but never the
    other direction, since a short forage slug could coincidentally appear
    inside an unrelated longer company name. Deliberately conservative: a
    wrong company on a resume is worse than a missed match."""
    target = normalize_company(company)
    if not target:
        return None
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM forage_sims WHERE completed_at IS NOT NULL"
        ).fetchall()
    for row in rows:
        sim_norm = normalize_company(row["company_slug"].replace("-", " "))
        if sim_norm and (sim_norm == target or sim_norm in target):
            return dict(row)
    return None


def find_forage_matches_for_companies(companies: list[str]) -> dict[str, list[dict]]:
    """Loose match (substring, min 4 chars) — used for recommendations, where
    a human reviews the suggestion before acting, so false positives are
    low-stakes. Returns {job_company: [sim, ...]} for incomplete sims only."""
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM forage_sims WHERE completed_at IS NULL"
        ).fetchall()]
    matches: dict[str, list[dict]] = {}
    for company in set(companies):
        norm = normalize_company(company)
        if len(norm) < 4:
            continue
        found = []
        for sim in rows:
            sim_norm = normalize_company(sim["company_slug"].replace("-", " "))
            if len(sim_norm) < 4:
                continue
            if norm == sim_norm or norm in sim_norm or sim_norm in norm:
                found.append(sim)
        if found:
            matches[company] = found
    return matches


# ── Confirmed skills ─────────────────────────────────────────────────────────
# Skills the candidate has manually confirmed they have, even if not yet
# reflected in master_profile.yaml — fed back into scoring/audit prompts so
# a skill flagged "missing" once doesn't keep getting flagged after the user
# says "yes I have this."

def _normalize_skill(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def add_confirmed_skill(skill: str) -> dict:
    skill = skill.strip()
    skill_id = _normalize_skill(skill)
    with connect() as conn:
        conn.execute("""
            INSERT INTO confirmed_skills (id, skill, added_at)
            VALUES (?, ?, ?)
            ON CONFLICT(id) DO NOTHING
        """, (skill_id, skill, now_iso()))
    return {"id": skill_id, "skill": skill}


def get_confirmed_skills() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM confirmed_skills ORDER BY skill").fetchall()
    return [dict(r) for r in rows]


# ── Push subscriptions ───────────────────────────────────────────────────────
# Web Push replaces the old Telegram bot for proactive notifications (digest,
# scout results, follow-up nudges). One row per browser/device that has
# granted notification permission and subscribed.

def save_push_subscription(endpoint: str, p256dh: str, auth: str) -> None:
    with connect() as conn:
        conn.execute("""
            INSERT INTO push_subscriptions (endpoint, p256dh, auth, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(endpoint) DO UPDATE SET p256dh=excluded.p256dh, auth=excluded.auth
        """, (endpoint, p256dh, auth, now_iso()))


def get_push_subscriptions() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM push_subscriptions").fetchall()
    return [dict(r) for r in rows]


def delete_push_subscription(endpoint: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))


# ── Ingested emails ──────────────────────────────────────────────────────────
# Job-alert emails already turned into jobs, keyed by RFC 822 Message-ID, so
# each email is parsed (and LLM-extracted) once no matter how often we poll.

def email_already_ingested(message_id: str) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM ingested_emails WHERE message_id=?", (message_id,)
        ).fetchone()
    return row is not None


def mark_email_ingested(message_id: str, source: str, jobs_found: int) -> None:
    with connect() as conn:
        conn.execute("""
            INSERT INTO ingested_emails (message_id, source, jobs_found, processed_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(message_id) DO NOTHING
        """, (message_id, source, jobs_found, now_iso()))


def remove_confirmed_skill(skill_id: str) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM confirmed_skills WHERE id=?", (skill_id,))
    return cur.rowcount > 0


if __name__ == "__main__":
    init_db()
    stats = get_stats()
    backend = "PostgreSQL" if _USE_PG else "SQLite"
    print(f"DB initialized ({backend})")
    print(f"Jobs tracked: {stats['total']} total, {stats['new']} new")


# ── Master-profile edits ─────────────────────────────────────────────────────

def add_profile_edit(edit: dict) -> dict:
    import uuid
    row = {
        "id": uuid.uuid4().hex[:12],
        "kind": edit["kind"],
        "entry_name": edit["entry_name"],
        "old_text": edit.get("old_text") or None,
        "new_text": edit["new_text"],
        "tags": json.dumps(edit.get("tags") or []),
        "source_quote": edit.get("source_quote") or "",
        "created_at": now_iso(),
    }
    with connect() as conn:
        conn.execute(
            "INSERT INTO profile_edits (id, kind, entry_name, old_text, new_text, tags, source_quote, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            tuple(row.values()),
        )
    return row


def get_profile_edits() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM profile_edits ORDER BY created_at").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["tags"] = json.loads(d.get("tags") or "[]")
        except Exception:
            d["tags"] = []
        out.append(d)
    return out


def delete_profile_edit(edit_id: str) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM profile_edits WHERE id=?", (edit_id,))
        return cur.rowcount > 0
