import hashlib
import json
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row

from src.configs.config import settings

_SESSION_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS businesses (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    business_id INTEGER REFERENCES businesses(id) ON DELETE SET NULL,
    business_name TEXT,
    status TEXT NOT NULL,
    snapshot TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
    id SERIAL PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    business_id INTEGER,
    platform TEXT NOT NULL,
    format TEXT DEFAULT '',
    variant_type TEXT NOT NULL,
    hook TEXT DEFAULT '',
    content TEXT NOT NULL,
    cta TEXT DEFAULT '',
    hashtags TEXT DEFAULT '[]',
    score INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_posts (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    post_id INTEGER REFERENCES posts(id) ON DELETE SET NULL,
    run_id TEXT REFERENCES runs(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    platform TEXT NOT NULL,
    content TEXT DEFAULT '',
    scheduled_date TEXT NOT NULL,
    scheduled_time TEXT NOT NULL DEFAULT '09:00',
    status TEXT NOT NULL DEFAULT 'scheduled',
    notes TEXT DEFAULT '',
    media_url TEXT NOT NULL DEFAULT '',
    views INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    saves INTEGER NOT NULL DEFAULT 0,
    perf_notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

ALTER TABLE scheduled_posts ADD COLUMN IF NOT EXISTS media_url TEXT NOT NULL DEFAULT '';
ALTER TABLE scheduled_posts ADD COLUMN IF NOT EXISTS views INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scheduled_posts ADD COLUMN IF NOT EXISTS likes INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scheduled_posts ADD COLUMN IF NOT EXISTS saves INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scheduled_posts ADD COLUMN IF NOT EXISTS perf_notes TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS ideas (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    business_id INTEGER REFERENCES businesses(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT 'Instagram',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'idea',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS templates (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'hook',
    platform TEXT NOT NULL DEFAULT 'All',
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS share_links (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    target_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


@contextmanager
def _db() -> Iterator[psycopg.Connection]:
    if not settings.DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set in .env")

    conn = psycopg.connect(
        settings.DATABASE_URL,
        row_factory=dict_row,
        autocommit=True,
        connect_timeout=15,
    )
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    with _db() as conn:
        conn.execute(SCHEMA)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt),
        200_000,
    ).hex()


# --------------------------------------------------
# Users & sessions
# --------------------------------------------------


def create_user(name: str, email: str, password: str) -> dict[str, Any] | None:
    salt = secrets.token_hex(16)
    try:
        with _db() as conn:
            row = conn.execute(
                "INSERT INTO users (name, email, password_hash, salt, created_at) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (name.strip(), email.strip().lower(), _hash_password(password, salt), salt, _now()),
            ).fetchone()
    except psycopg.errors.UniqueViolation:
        return None

    return {"id": row["id"], "name": name.strip(), "email": email.strip().lower()}


def verify_user(email: str, password: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE email = %s", (email.strip().lower(),)
        ).fetchone()

    if row is None:
        return None

    if _hash_password(password, row["salt"]) != row["password_hash"]:
        return None

    return {"id": row["id"], "name": row["name"], "email": row["email"]}


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    with _db() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (%s, %s, %s, %s)",
            (
                token,
                user_id,
                now.isoformat(timespec="seconds"),
                (now + timedelta(days=_SESSION_DAYS)).isoformat(timespec="seconds"),
            ),
        )
    return token


def get_user_by_token(token: str) -> dict[str, Any] | None:
    if not token:
        return None
    with _db() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.name, u.email
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token = %s AND s.expires_at > %s
            """,
            (token, datetime.now(timezone.utc).isoformat(timespec="seconds")),
        ).fetchone()

    return dict(row) if row else None


def delete_session(token: str) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM sessions WHERE token = %s", (token,))


# --------------------------------------------------
# Businesses
# --------------------------------------------------


def create_business(user_id: int, name: str, payload: dict[str, Any]) -> dict[str, Any]:
    created_at = _now()
    with _db() as conn:
        row = conn.execute(
            "INSERT INTO businesses (user_id, name, payload, created_at) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (user_id, name, json.dumps(payload), created_at),
        ).fetchone()

    return {"id": row["id"], "name": name, "payload": payload, "created_at": created_at}


def list_businesses(user_id: int) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, name, payload, created_at FROM businesses "
            "WHERE user_id = %s ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()

    return [
        {
            "id": row["id"],
            "name": row["name"],
            "payload": json.loads(row["payload"]),
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def get_business(user_id: int, business_id: int) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT id, name, payload, created_at FROM businesses "
            "WHERE id = %s AND user_id = %s",
            (business_id, user_id),
        ).fetchone()

    if row is None:
        return None

    return {
        "id": row["id"],
        "name": row["name"],
        "payload": json.loads(row["payload"]),
        "created_at": row["created_at"],
    }


def update_business(
    user_id: int, business_id: int, name: str, payload: dict[str, Any]
) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            "UPDATE businesses SET name = %s, payload = %s "
            "WHERE id = %s AND user_id = %s RETURNING id, name, payload, created_at",
            (name, json.dumps(payload), business_id, user_id),
        ).fetchone()

    if row is None:
        return None

    return {
        "id": row["id"],
        "name": row["name"],
        "payload": json.loads(row["payload"]),
        "created_at": row["created_at"],
    }


def delete_business(user_id: int, business_id: int) -> bool:
    with _db() as conn:
        cursor = conn.execute(
            "DELETE FROM businesses WHERE id = %s AND user_id = %s",
            (business_id, user_id),
        )
    return cursor.rowcount > 0


# --------------------------------------------------
# Runs
# --------------------------------------------------


def create_run(
    run_id: str,
    user_id: int,
    business_id: int | None,
    business_name: str,
    status: str = "running",
) -> None:
    with _db() as conn:
        conn.execute(
            "INSERT INTO runs (id, user_id, business_id, business_name, status, created_at, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (run_id, user_id, business_id, business_name, status, _now(), _now()),
        )


def save_run_snapshot(run_id: str, status: str, snapshot: dict[str, Any]) -> None:
    with _db() as conn:
        conn.execute(
            "UPDATE runs SET status = %s, snapshot = %s, updated_at = %s WHERE id = %s",
            (status, json.dumps(snapshot), _now(), run_id),
        )


def get_run(run_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = %s", (run_id,)).fetchone()

    if row is None:
        return None

    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "business_id": row["business_id"],
        "business_name": row["business_name"],
        "status": row["status"],
        "snapshot": json.loads(row["snapshot"]) if row["snapshot"] else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_runs(user_id: int) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, business_id, business_name, status, created_at, updated_at "
            "FROM runs WHERE user_id = %s ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()

    return [dict(row) for row in rows]


# --------------------------------------------------
# Posts (approved content)
# --------------------------------------------------


def save_posts(run_id: str, user_id: int, business_id: int | None, posts: list[dict[str, Any]]) -> None:
    if not posts:
        return

    now = _now()
    with _db() as conn:
        conn.execute("DELETE FROM posts WHERE run_id = %s", (run_id,))
        for post in posts:
            conn.execute(
                """
                INSERT INTO posts
                (run_id, user_id, business_id, platform, format, variant_type,
                 hook, content, cta, hashtags, score, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    run_id,
                    user_id,
                    business_id,
                    post.get("platform", "Unknown"),
                    post.get("format", ""),
                    post.get("variant_type", "main"),
                    post.get("hook", ""),
                    post.get("content", ""),
                    post.get("cta", ""),
                    json.dumps(post.get("hashtags", [])),
                    post.get("score"),
                    now,
                ),
            )


def get_run_posts(run_id: str) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM posts WHERE run_id = %s ORDER BY id ASC", (run_id,)
        ).fetchall()

    return [
        {
            "id": row["id"],
            "run_id": row["run_id"],
            "platform": row["platform"],
            "format": row["format"],
            "variant_type": row["variant_type"],
            "hook": row["hook"],
            "content": row["content"],
            "cta": row["cta"],
            "hashtags": json.loads(row["hashtags"] or "[]"),
            "score": row["score"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def update_post(user_id: int, post_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
    allowed_text = {"hook", "content", "cta"}
    updates: dict[str, Any] = {}
    for key in allowed_text:
        if key in data and data[key] is not None:
            updates[key] = str(data[key]).strip()
    if "hashtags" in data and data["hashtags"] is not None:
        tags = [str(t).strip().lstrip("#") for t in data["hashtags"] if str(t).strip()]
        updates["hashtags"] = json.dumps(tags)

    if not updates:
        with _db() as conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s AND user_id = %s",
                (post_id, user_id),
            ).fetchone()
    else:
        assignments = ", ".join(f"{col} = %s" for col in updates)
        params = [*updates.values(), post_id, user_id]
        with _db() as conn:
            row = conn.execute(
                f"UPDATE posts SET {assignments} WHERE id = %s AND user_id = %s RETURNING *",
                params,
            ).fetchone()

    if row is None:
        return None

    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "platform": row["platform"],
        "format": row["format"],
        "variant_type": row["variant_type"],
        "hook": row["hook"],
        "content": row["content"],
        "cta": row["cta"],
        "hashtags": json.loads(row["hashtags"] or "[]"),
        "score": row["score"],
        "created_at": row["created_at"],
    }


def list_content(user_id: int) -> list[dict[str, Any]]:
    with _db() as conn:
        run_rows = conn.execute(
            """
            SELECT id, business_id, business_name, status, created_at, snapshot
            FROM runs
            WHERE user_id = %s AND status = 'completed'
            ORDER BY created_at DESC
            """,
            (user_id,),
        ).fetchall()

        runs: list[dict[str, Any]] = []
        for run in run_rows:
            post_rows = conn.execute(
                "SELECT * FROM posts WHERE run_id = %s ORDER BY id ASC",
                (run["id"],),
            ).fetchall()
            if not post_rows:
                continue

            posts = [
                {
                    "id": row["id"],
                    "platform": row["platform"],
                    "format": row["format"],
                    "variant_type": row["variant_type"],
                    "hook": row["hook"],
                    "content": row["content"],
                    "cta": row["cta"],
                    "hashtags": json.loads(row["hashtags"] or "[]"),
                }
                for row in post_rows
            ]
            main_posts = [p for p in posts if p["variant_type"] == "main"]

            score = None
            if run["snapshot"]:
                evaluation = json.loads(run["snapshot"]).get("evaluation") or {}
                score = evaluation.get("overall_score")

            runs.append(
                {
                    "run_id": run["id"],
                    "business_name": run["business_name"],
                    "created_at": run["created_at"],
                    "score": score,
                    "platforms": sorted({p["platform"] for p in main_posts}),
                    "preview": (main_posts[0]["content"][:220] if main_posts else ""),
                    "posts": posts,
                }
            )

    return runs


# --------------------------------------------------
# Scheduled posts (content calendar)
# --------------------------------------------------


def _format_scheduled_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "post_id": row["post_id"],
        "run_id": row["run_id"],
        "title": row["title"],
        "platform": row["platform"],
        "content": row["content"] or "",
        "scheduled_date": row["scheduled_date"],
        "scheduled_time": row["scheduled_time"] or "09:00",
        "status": row["status"],
        "notes": row["notes"] or "",
        "media_url": row.get("media_url") or "",
        "views": int(row.get("views") or 0),
        "likes": int(row.get("likes") or 0),
        "saves": int(row.get("saves") or 0),
        "perf_notes": row.get("perf_notes") or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_scheduled_posts(user_id: int, month: str | None = None) -> list[dict[str, Any]]:
    with _db() as conn:
        if month:
            rows = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE user_id = %s AND scheduled_date LIKE %s
                ORDER BY scheduled_date ASC, scheduled_time ASC, id ASC
                """,
                (user_id, f"{month}%"),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM scheduled_posts
                WHERE user_id = %s
                ORDER BY scheduled_date ASC, scheduled_time ASC, id ASC
                """,
                (user_id,),
            ).fetchall()

    return [_format_scheduled_row(row) for row in rows]


def get_scheduled_post(user_id: int, item_id: int) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM scheduled_posts WHERE id = %s AND user_id = %s",
            (item_id, user_id),
        ).fetchone()

    return _format_scheduled_row(row) if row else None


def create_scheduled_post(user_id: int, data: dict[str, Any]) -> dict[str, Any]:
    now = _now()
    with _db() as conn:
        post_id = data.get("post_id")
        run_id = data.get("run_id")

        if post_id is not None:
            owned_post = conn.execute(
                "SELECT id, run_id FROM posts WHERE id = %s AND user_id = %s",
                (post_id, user_id),
            ).fetchone()
            if owned_post is None:
                post_id = None
            elif not run_id:
                run_id = owned_post["run_id"]

        if run_id is not None:
            owned_run = conn.execute(
                "SELECT id FROM runs WHERE id = %s AND user_id = %s",
                (run_id, user_id),
            ).fetchone()
            if owned_run is None:
                run_id = None

        row = conn.execute(
            """
            INSERT INTO scheduled_posts
            (user_id, post_id, run_id, title, platform, content,
             scheduled_date, scheduled_time, status, notes,
             media_url, views, likes, saves, perf_notes, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                user_id,
                post_id,
                run_id,
                data["title"].strip(),
                data["platform"].strip(),
                (data.get("content") or "").strip(),
                data["scheduled_date"],
                data.get("scheduled_time") or "09:00",
                data.get("status") or "scheduled",
                (data.get("notes") or "").strip(),
                (data.get("media_url") or "").strip(),
                max(0, int(data.get("views") or 0)),
                max(0, int(data.get("likes") or 0)),
                max(0, int(data.get("saves") or 0)),
                (data.get("perf_notes") or "").strip(),
                now,
                now,
            ),
        ).fetchone()

    return _format_scheduled_row(row)


def update_scheduled_post(user_id: int, item_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
    allowed = {
        "title",
        "platform",
        "content",
        "scheduled_date",
        "scheduled_time",
        "status",
        "notes",
        "media_url",
        "views",
        "likes",
        "saves",
        "perf_notes",
    }
    int_fields = {"views", "likes", "saves"}
    updates: dict[str, Any] = {}
    for key, value in data.items():
        if key in allowed and value is not None:
            if key in int_fields:
                updates[key] = max(0, int(value))
            else:
                updates[key] = value.strip() if isinstance(value, str) else value

    if not updates:
        return get_scheduled_post(user_id, item_id)

    updates["updated_at"] = _now()
    assignments = ", ".join(f"{col} = %s" for col in updates)
    params = [*updates.values(), item_id, user_id]

    with _db() as conn:
        row = conn.execute(
            f"UPDATE scheduled_posts SET {assignments} WHERE id = %s AND user_id = %s RETURNING *",
            params,
        ).fetchone()

    return _format_scheduled_row(row) if row else None


def delete_scheduled_post(user_id: int, item_id: int) -> bool:
    with _db() as conn:
        cursor = conn.execute(
            "DELETE FROM scheduled_posts WHERE id = %s AND user_id = %s",
            (item_id, user_id),
        )
    return cursor.rowcount > 0


# --------------------------------------------------
# Ideas backlog
# --------------------------------------------------


def list_ideas(user_id: int) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM ideas WHERE user_id = %s ORDER BY updated_at DESC, id DESC",
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def create_idea(user_id: int, data: dict[str, Any]) -> dict[str, Any]:
    now = _now()
    with _db() as conn:
        business_id = data.get("business_id")
        if business_id is not None:
            owned = conn.execute(
                "SELECT id FROM businesses WHERE id = %s AND user_id = %s",
                (business_id, user_id),
            ).fetchone()
            if owned is None:
                business_id = None
        row = conn.execute(
            """
            INSERT INTO ideas (user_id, business_id, title, platform, notes, status, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                user_id,
                business_id,
                data["title"].strip(),
                (data.get("platform") or "Instagram").strip(),
                (data.get("notes") or "").strip(),
                data.get("status") or "idea",
                now,
                now,
            ),
        ).fetchone()
    return dict(row)


def update_idea(user_id: int, idea_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
    allowed = {"title", "platform", "notes", "status"}
    updates: dict[str, Any] = {}
    for key, value in data.items():
        if key in allowed and value is not None:
            updates[key] = value.strip() if isinstance(value, str) else value
    if not updates:
        with _db() as conn:
            row = conn.execute(
                "SELECT * FROM ideas WHERE id = %s AND user_id = %s",
                (idea_id, user_id),
            ).fetchone()
        return dict(row) if row else None

    updates["updated_at"] = _now()
    assignments = ", ".join(f"{col} = %s" for col in updates)
    params = [*updates.values(), idea_id, user_id]
    with _db() as conn:
        row = conn.execute(
            f"UPDATE ideas SET {assignments} WHERE id = %s AND user_id = %s RETURNING *",
            params,
        ).fetchone()
    return dict(row) if row else None


def delete_idea(user_id: int, idea_id: int) -> bool:
    with _db() as conn:
        cursor = conn.execute(
            "DELETE FROM ideas WHERE id = %s AND user_id = %s",
            (idea_id, user_id),
        )
    return cursor.rowcount > 0


# --------------------------------------------------
# Script templates & hashtag collections
# --------------------------------------------------


def list_templates(user_id: int) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM templates WHERE user_id = %s ORDER BY created_at DESC, id DESC",
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def create_template(user_id: int, data: dict[str, Any]) -> dict[str, Any]:
    with _db() as conn:
        row = conn.execute(
            """
            INSERT INTO templates (user_id, name, kind, platform, content, created_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                user_id,
                data["name"].strip(),
                data.get("kind") or "hook",
                (data.get("platform") or "All").strip(),
                data["content"].strip(),
                _now(),
            ),
        ).fetchone()
    return dict(row)


def delete_template(user_id: int, template_id: int) -> bool:
    with _db() as conn:
        cursor = conn.execute(
            "DELETE FROM templates WHERE id = %s AND user_id = %s",
            (template_id, user_id),
        )
    return cursor.rowcount > 0


# --------------------------------------------------
# Shareable read-only links
# --------------------------------------------------


def create_or_get_share_link(user_id: int, kind: str, target_id: str = "") -> dict[str, Any] | None:
    target = str(target_id or "")
    with _db() as conn:
        if kind == "content":
            owned = conn.execute(
                "SELECT id FROM runs WHERE id = %s AND user_id = %s",
                (target, user_id),
            ).fetchone()
            if owned is None:
                return None

        existing = conn.execute(
            "SELECT token, kind, target_id, created_at FROM share_links "
            "WHERE user_id = %s AND kind = %s AND target_id = %s",
            (user_id, kind, target),
        ).fetchone()
        if existing:
            return dict(existing)

        token = secrets.token_urlsafe(12)
        created_at = _now()
        conn.execute(
            "INSERT INTO share_links (token, user_id, kind, target_id, created_at) "
            "VALUES (%s, %s, %s, %s, %s)",
            (token, user_id, kind, target, created_at),
        )
        return {"token": token, "kind": kind, "target_id": target, "created_at": created_at}


def get_share_payload(token: str) -> dict[str, Any] | None:
    with _db() as conn:
        link = conn.execute(
            "SELECT token, user_id, kind, target_id, created_at FROM share_links WHERE token = %s",
            (token,),
        ).fetchone()
        if link is None:
            return None

        owner = conn.execute(
            "SELECT name FROM users WHERE id = %s", (link["user_id"],)
        ).fetchone()
        owner_name = owner["name"] if owner else "Creator"

        if link["kind"] == "calendar":
            rows = conn.execute(
                """
                SELECT title, platform, content, scheduled_date, scheduled_time, status
                FROM scheduled_posts
                WHERE user_id = %s
                ORDER BY scheduled_date ASC, scheduled_time ASC, id ASC
                """,
                (link["user_id"],),
            ).fetchall()
            return {
                "kind": "calendar",
                "owner_name": owner_name,
                "created_at": link["created_at"],
                "items": [dict(r) for r in rows],
            }

        run = conn.execute(
            "SELECT id, business_name, created_at, snapshot FROM runs WHERE id = %s AND user_id = %s",
            (link["target_id"], link["user_id"]),
        ).fetchone()
        if run is None:
            return None

        post_rows = conn.execute(
            "SELECT id, platform, format, variant_type, hook, content, cta, hashtags "
            "FROM posts WHERE run_id = %s ORDER BY id ASC",
            (run["id"],),
        ).fetchall()
        posts = [
            {
                "id": r["id"],
                "platform": r["platform"],
                "format": r["format"],
                "variant_type": r["variant_type"],
                "hook": r["hook"],
                "content": r["content"],
                "cta": r["cta"],
                "hashtags": json.loads(r["hashtags"] or "[]"),
            }
            for r in post_rows
        ]
        score = None
        if run["snapshot"]:
            score = (json.loads(run["snapshot"]).get("evaluation") or {}).get("overall_score")

        return {
            "kind": "content",
            "owner_name": owner_name,
            "business_name": run["business_name"],
            "created_at": run["created_at"],
            "score": score,
            "main_posts": [p for p in posts if p["variant_type"] == "main"],
            "variants": [p for p in posts if p["variant_type"] == "variant"],
        }


try:
    init_db()
except Exception as error:
    print(f"Database init failed: {error}")
