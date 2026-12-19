"""Postini database layer (SQLite) - multi-user, private data per user.

Platform-neutral: user_id is the Discord user id (works for any chat platform).
Isolation rule: EVERY data function takes a user_id and EVERY query filters by it.
Nothing here ever returns another user's rows.
"""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).with_name("postini.db")

# tables that hold a user's personal data (used by delete_user_data)
USER_TABLES = ["profile", "posts", "feedback", "trends", "reminders", "checkins", "messages"]


def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init():
    conn = _connect()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id    INTEGER PRIMARY KEY,
            username   TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS profile (
            user_id    INTEGER NOT NULL,
            field      TEXT NOT NULL,
            value      TEXT,
            source     TEXT CHECK (source IN ('stated', 'inferred')),
            confidence REAL,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, field)
        );

        CREATE TABLE IF NOT EXISTS posts (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL,
            platform   TEXT,
            hook       TEXT,
            caption    TEXT,
            hashtags   TEXT,
            best_time  TEXT,
            why        TEXT,
            status     TEXT DEFAULT 'draft',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS messages (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL,
            role       TEXT CHECK (role IN ('user', 'assistant')),
            text       TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS feedback (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL,
            draft_id   INTEGER,
            action     TEXT CHECK (action IN ('approve', 'edit', 'skip')),
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS trends (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            text    TEXT,
            source  TEXT,
            date    TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS reminders (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            text    TEXT,
            run_at  TEXT
        );

        CREATE TABLE IF NOT EXISTS checkins (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            score   INTEGER,
            note    TEXT,
            date    TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_posts_user     ON posts(user_id);
        CREATE INDEX IF NOT EXISTS idx_feedback_user  ON feedback(user_id);
        CREATE INDEX IF NOT EXISTS idx_trends_user    ON trends(user_id);
        CREATE INDEX IF NOT EXISTS idx_reminders_user ON reminders(user_id);
        CREATE INDEX IF NOT EXISTS idx_checkins_user  ON checkins(user_id);
        CREATE INDEX IF NOT EXISTS idx_messages_user  ON messages(user_id);
        """
    )
    _migrate_posts(conn)
    conn.commit()
    conn.close()


def _migrate_posts(conn):
    """Older postini.db files have a smaller posts table: add the new columns."""
    have = {r["name"] for r in conn.execute("PRAGMA table_info(posts)")}
    for col in ("hook", "hashtags", "best_time", "why"):
        if col not in have:
            conn.execute(f"ALTER TABLE posts ADD COLUMN {col} TEXT")


# ---------- users ----------
def get_user(user_id: int):
    conn = _connect()
    row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return row


def register_user(user_id: int, username) -> bool:
    """Returns True if this is a NEW user, False if already registered."""
    conn = _connect()
    cur = conn.execute(
        "INSERT OR IGNORE INTO users (user_id, username) VALUES (?, ?)",
        (user_id, username),
    )
    conn.commit()
    is_new = cur.rowcount == 1
    conn.close()
    return is_new


# ---------- profile ----------
def set_profile(user_id: int, field: str, value: str, source: str = "stated",
                confidence: float = 1.0):
    conn = _connect()
    conn.execute(
        """
        INSERT INTO profile (user_id, field, value, source, confidence)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(user_id, field) DO UPDATE SET
            value = excluded.value, source = excluded.source,
            confidence = excluded.confidence, updated_at = CURRENT_TIMESTAMP
        """,
        (user_id, field, value, source, confidence),
    )
    conn.commit()
    conn.close()


def get_profile(user_id: int):
    conn = _connect()
    rows = conn.execute(
        "SELECT field, value, source, confidence FROM profile "
        "WHERE user_id = ? ORDER BY field",
        (user_id,),
    ).fetchall()
    conn.close()
    return rows


def get_profile_field(user_id: int, field: str):
    conn = _connect()
    row = conn.execute(
        "SELECT field, value, source, confidence FROM profile "
        "WHERE user_id = ? AND field = ?",
        (user_id, field),
    ).fetchone()
    conn.close()
    return row


def delete_profile_field(user_id: int, field: str) -> bool:
    conn = _connect()
    cur = conn.execute(
        "DELETE FROM profile WHERE user_id = ? AND field = ?", (user_id, field)
    )
    conn.commit()
    deleted = cur.rowcount > 0
    conn.close()
    return deleted


# ---------- conversation history (sliding window) ----------
HISTORY_KEEP = 40     # rows kept per user on disk; only the last ~10 are sent to the LLM


def add_message(user_id: int, role: str, text: str):
    conn = _connect()
    conn.execute(
        "INSERT INTO messages (user_id, role, text) VALUES (?, ?, ?)",
        (user_id, role, text),
    )
    conn.execute(
        "DELETE FROM messages WHERE user_id = ? AND id NOT IN "
        "(SELECT id FROM messages WHERE user_id = ? ORDER BY id DESC LIMIT ?)",
        (user_id, user_id, HISTORY_KEEP),
    )
    conn.commit()
    conn.close()


def get_recent_messages(user_id: int, n: int = 10):
    """Oldest-first list of the last n messages of THIS user."""
    conn = _connect()
    rows = conn.execute(
        "SELECT role, text FROM messages WHERE user_id = ? "
        "ORDER BY id DESC LIMIT ?",
        (user_id, n),
    ).fetchall()
    conn.close()
    return list(reversed(rows))


# ---------- posts and feedback ----------
def add_post(user_id: int, platform: str, hook: str, caption: str,
             hashtags: str, best_time: str, why: str) -> int:
    conn = _connect()
    cur = conn.execute(
        "INSERT INTO posts (user_id, platform, hook, caption, hashtags, best_time, why) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_id, platform, hook, caption, hashtags, best_time, why),
    )
    conn.commit()
    post_id = cur.lastrowid
    conn.close()
    return post_id


def get_post(user_id: int, post_id: int):
    conn = _connect()
    row = conn.execute(
        "SELECT * FROM posts WHERE id = ? AND user_id = ?", (post_id, user_id)
    ).fetchone()
    conn.close()
    return row


def set_post_status(user_id: int, post_id: int, status: str) -> bool:
    conn = _connect()
    cur = conn.execute(
        "UPDATE posts SET status = ? WHERE id = ? AND user_id = ?",
        (status, post_id, user_id),
    )
    conn.commit()
    ok = cur.rowcount > 0
    conn.close()
    return ok


def get_recent_posts(user_id: int, n: int = 5):
    conn = _connect()
    rows = conn.execute(
        "SELECT id, platform, hook, caption, status, created_at FROM posts "
        "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, n),
    ).fetchall()
    conn.close()
    return rows


def add_feedback(user_id: int, draft_id: int, action: str):
    conn = _connect()
    conn.execute(
        "INSERT INTO feedback (user_id, draft_id, action) VALUES (?, ?, ?)",
        (user_id, draft_id, action),
    )
    conn.commit()
    conn.close()


def behavior_counts(user_id: int) -> dict:
    conn = _connect()
    rows = conn.execute(
        "SELECT action, COUNT(*) AS n FROM feedback WHERE user_id = ? GROUP BY action",
        (user_id,),
    ).fetchall()
    conn.close()
    counts = {"approve": 0, "edit": 0, "skip": 0}
    counts.update({r["action"]: r["n"] for r in rows})
    return counts


# ---------- trends (only what the user gave us) ----------
def add_trend(user_id: int, text: str, source: str):
    conn = _connect()
    conn.execute(
        "INSERT INTO trends (user_id, text, source) VALUES (?, ?, ?)",
        (user_id, text, source),
    )
    conn.commit()
    conn.close()


def get_recent_trends(user_id: int, days: int = 14):
    conn = _connect()
    rows = conn.execute(
        "SELECT text, source, date FROM trends WHERE user_id = ? "
        "AND date >= datetime('now', ?) ORDER BY id DESC LIMIT 20",
        (user_id, f"-{int(days)} days"),
    ).fetchall()
    conn.close()
    return rows


# ---------- privacy ----------
def delete_user_data(user_id: int):
    """Erase EVERYTHING about one user (and only that user)."""
    conn = _connect()
    for table in USER_TABLES:
        conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()
