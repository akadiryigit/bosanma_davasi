"""Tracing: one trace per question, one span per model call, tool call or cache step.

Stored in the same SQLite database and shown on the /izleme page, so every
answer can be audited: which model was chosen and why, which tools ran with
which inputs, what they returned, how long each step took and what it cost.
"""
import json
import sqlite3
import time
from contextlib import contextmanager

from .pricing import cost_usd, usage_numbers

PREVIEW_CHARS = 4000

SCHEMA = """
CREATE TABLE IF NOT EXISTS traces (
    id INTEGER PRIMARY KEY,
    conv_id INTEGER,
    user_name TEXT,
    question TEXT,
    kind TEXT NOT NULL DEFAULT 'chat',   -- chat | analyze
    tier TEXT, model TEXT, route_reason TEXT,
    cache_hit INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',  -- running | ok | error
    error TEXT,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f', 'now')),
    duration_ms INTEGER,
    input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0, cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS traces_started ON traces(started_at);
CREATE TABLE IF NOT EXISTS spans (
    id INTEGER PRIMARY KEY,
    trace_id INTEGER NOT NULL REFERENCES traces(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,                  -- router | cache | llm | tool
    name TEXT NOT NULL,
    started_at TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    input TEXT, output TEXT,
    model TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0, cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    error TEXT,
    meta TEXT
);
CREATE INDEX IF NOT EXISTS spans_trace ON spans(trace_id, id);
"""


def _preview(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        value = json.dumps(_strip_binary(value), ensure_ascii=False)
    return value if len(value) <= PREVIEW_CHARS else value[:PREVIEW_CHARS] + f"… (+{len(value) - PREVIEW_CHARS} karakter)"


_OPAQUE_KEYS = {"encrypted_content": "<şifreli akıl yürütme>"}


def _strip_binary(value):
    """Replace base64 images/PDFs (data URLs) and encrypted reasoning with short
    notes before storing, so the preview shows the readable content."""
    if isinstance(value, dict):
        return {k: _OPAQUE_KEYS[k] if k in _OPAQUE_KEYS and v else _strip_binary(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_binary(v) for v in value]
    if isinstance(value, str) and value.startswith("data:") and ";base64," in value[:80]:
        return f"<{len(value) * 3 // 4} bayt {value[5:value.index(';')]}>"
    return value


class Span:
    def __init__(self):
        self.output = None
        self.model = None
        self.numbers = None
        self.flex = False
        self.error = None
        self.meta = {}

    def set_usage(self, model: str, usage, web_searches: int = 0) -> None:
        self.model = model
        self.numbers = usage_numbers(usage, web_searches)

    def add_usage(self, model: str, usage) -> None:
        """For spans covering several calls to the same model (e.g. cache judge)."""
        numbers = usage_numbers(usage)
        if self.numbers:
            numbers = {k: self.numbers[k] + numbers[k] for k in numbers}
        self.model, self.numbers = model, numbers


class Trace:
    def __init__(self, conn: sqlite3.Connection, *, conv_id=None, user=None, question=None, kind="chat"):
        self.conn = conn
        self._t0 = time.perf_counter()
        self.id = conn.execute(
            "INSERT INTO traces(conv_id, user_name, question, kind) VALUES (?,?,?,?)",
            (conv_id, user, _preview(question), kind),
        ).lastrowid
        conn.commit()

    def update(self, **fields) -> None:
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE traces SET {cols} WHERE id = ?", (*fields.values(), self.id))
        self.conn.commit()

    @contextmanager
    def span(self, kind: str, name: str, input=None):
        started = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())  # UTC, like traces.started_at
        t0 = time.perf_counter()
        span = Span()
        try:
            yield span
        except Exception as e:
            span.error = f"{type(e).__name__}: {e}"
            raise
        finally:
            self._write(span, kind, name, input, started, int((time.perf_counter() - t0) * 1000))

    def _write(self, span: Span, kind, name, input, started, duration_ms) -> None:
        n = span.numbers or {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "web_searches": 0}
        cost = cost_usd(span.model, n, flex=span.flex) if span.model else 0.0
        if n["web_searches"]:
            span.meta["web_searches"] = n["web_searches"]
        if span.flex:
            span.meta["service_tier"] = "flex"
        write = n["cache_write"]
        self.conn.execute(
            """INSERT INTO spans(trace_id, kind, name, started_at, duration_ms, input, output, model,
                                 input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, error, meta)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (self.id, kind, name, started, duration_ms, _preview(input), _preview(span.output), span.model,
             n["input"], n["output"], n["cache_read"], write, cost, span.error,
             json.dumps(span.meta, ensure_ascii=False) if span.meta else None),
        )
        self.conn.execute(
            """UPDATE traces SET input_tokens = input_tokens + ?, output_tokens = output_tokens + ?,
                   cache_read_tokens = cache_read_tokens + ?, cache_write_tokens = cache_write_tokens + ?,
                   cost_usd = cost_usd + ? WHERE id = ?""",
            (n["input"], n["output"], n["cache_read"], write, cost, self.id),
        )
        self.conn.commit()

    def finish(self, status: str = "ok", error: str | None = None) -> None:
        self.update(status=status, error=error, duration_ms=int((time.perf_counter() - self._t0) * 1000))
