import sqlite3

from . import config, semcache, trace

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,          -- line order in _chat.txt, stable across re-imports
    ts TEXT NOT NULL,                -- ISO 8601 local time
    sender TEXT NOT NULL,            -- 'Abdulkadir' | 'Ecenur'
    kind TEXT NOT NULL,              -- text | attachment | omitted | deleted | call | system
    text TEXT NOT NULL,
    attachment TEXT                  -- file name inside whatsapp/
);
CREATE INDEX IF NOT EXISTS messages_ts ON messages(ts);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(norm, tokenize='unicode61');

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,       -- relative to DATA_DIR
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    kind TEXT NOT NULL,              -- pdf | image | video | audio | sheet | docx | text
    pages INTEGER NOT NULL DEFAULT 0,
    mtime REAL NOT NULL,
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    note TEXT NOT NULL DEFAULT '',
    sha256 TEXT,                     -- identical files are indexed once
    description TEXT NOT NULL DEFAULT ''  -- AI description of a photo (dava.analyze)
);
CREATE INDEX IF NOT EXISTS documents_sha ON documents(sha256);
CREATE TABLE IF NOT EXISTS doc_pages (
    id INTEGER PRIMARY KEY,
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS doc_pages_doc ON doc_pages(doc_id, page);
CREATE VIRTUAL TABLE IF NOT EXISTS doc_fts USING fts5(norm, tokenize='unicode61');

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS users (
    name TEXT PRIMARY KEY,                   -- login name, never shown when a display name exists
    pw_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
    -- profile columns (display_name, title, phone, email, updated_at) are added by _migrate()
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- never reused: traces keep pointing at the right conversation
    user_name TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    conv_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content_json TEXT NOT NULL,      -- exact API content, replayed unchanged
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS turns_conv ON turns(conv_id, id);

-- Correspondence between client and lawyer (dava/correspondence.py)
CREATE TABLE IF NOT EXISTS letters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'mesaj',      -- mesaj | talep (a request for documents/information)
    status TEXT,                             -- for talep: acik | tamam
    reply_to INTEGER REFERENCES letters(id) ON DELETE SET NULL,
    doc_ids TEXT NOT NULL DEFAULT '[]',      -- attached files, indexed as evidence
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    closed_at TEXT,
    closed_by TEXT
);
-- Access and activity log for the monitoring page (dava/audit.py)
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    user_name TEXT,                          -- who (for failed logins: the name that was tried)
    event TEXT NOT NULL,                     -- giris | giris_hatali | cikis | dosya_acildi | yukleme | yazisma | ...
    detail TEXT NOT NULL DEFAULT '',
    ip TEXT,
    user_agent TEXT
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
CREATE TABLE IF NOT EXISTS letters_seen (
    user_name TEXT PRIMARY KEY,
    last_id INTEGER NOT NULL DEFAULT 0
);
"""


def connect() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA + trace.SCHEMA + semcache.SCHEMA)
    _migrate(conn)
    return conn


# Columns added after the first deployment; ALTER TABLE keeps the existing rows on the server.
_ADDED_COLUMNS = {
    "users": {
        "display_name": "TEXT NOT NULL DEFAULT ''",   # e.g. "Avukat Hilal"
        "title": "TEXT NOT NULL DEFAULT ''",          # e.g. "Avukat", "Müvekkil"
        "phone": "TEXT NOT NULL DEFAULT ''",          # WhatsApp number, international format
        "email": "TEXT NOT NULL DEFAULT ''",
        "updated_at": "TEXT",
    },
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _ADDED_COLUMNS.items():
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for column, ddl in columns.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    conn.commit()
