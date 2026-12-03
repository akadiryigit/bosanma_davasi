"""Semantic answer cache for repeated stand-alone questions.

Embeddings alone are not safe here: in testing, "Ecenur'un Ocak maaşı" and
"Ecenur'un Şubat maaşı" scored 0.98 similarity, higher than real paraphrases.
So a cached answer is reused only when all three checks pass:

1. embedding similarity >= SHORTLIST (finds candidates, decides nothing),
2. the same numbers, months and people appear in both questions,
3. Haiku confirms that an answer to one fully answers the other.

Entries also expire whenever the evidence changes (new documents, a new chat
export, an edited case summary or prompt), so a stale answer is never served.
"""
import asyncio
import hashlib
import re
import sqlite3
from functools import lru_cache
from importlib.resources import files

import numpy as np

from . import config
from .llm import json_call
from .text import normalize

EMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
JUDGE_MODEL = config.MODEL_FAST
SHORTLIST = 0.70
MAX_CANDIDATES = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS semcache (
    id INTEGER PRIMARY KEY,
    question TEXT NOT NULL,
    embedding BLOB NOT NULL,
    answer TEXT NOT NULL,
    model TEXT NOT NULL,
    evidence_version TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    hits INTEGER NOT NULL DEFAULT 0
);
"""

MONTHS = ["ocak", "subat", "mart", "nisan", "mayis", "haziran", "temmuz", "agustos", "eylul", "ekim", "kasim", "aralik"]
PEOPLE = ["abdulkadir", "ecenur", "hilal", "kaptanoglu", "edanur", "baba", "anne", "kardes", "dayi"]

JUDGE_PROMPT = """İki soru aynı boşanma davası hakkında. Soru A'ya verilmiş eksiksiz bir cevap, Soru B için de tamamen doğru ve eksiksiz bir cevap olur mu?

Yalnızca şu koşulların hepsi sağlanıyorsa true de: aynı kişiler, aynı tarih/dönem, aynı belge veya olay, aynı yön (lehe/aleyhe, önce/sonra, alan/veren) ve aynı kapsam (biri liste diğeri tek olgu istemiyor). En küçük şüphede false de."""

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {"same": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["same", "reason"],
    "additionalProperties": False,
}


@lru_cache(maxsize=1)
def _embedder():
    from fastembed import TextEmbedding
    # Under DATA_DIR so the ~220 MB model survives restarts instead of re-downloading
    return TextEmbedding(EMBED_MODEL, cache_dir=str(config.DATA_DIR / "modeller"))


def embed(text: str) -> np.ndarray:
    vector = next(iter(_embedder().embed([text]))).astype(np.float32)
    return vector / np.linalg.norm(vector)


def warm_up() -> None:
    """Load (and on first run download) the model ahead of the first question."""
    embed("ısınma")


def evidence_version(conn: sqlite3.Connection) -> str:
    """Changes whenever anything the model could cite or is told changes."""
    docs = conn.execute("SELECT count(*), coalesce(sum(id), 0), coalesce(max(mtime), 0) FROM documents").fetchone()
    chat = conn.execute("SELECT value FROM meta WHERE key = 'chat_mtime'").fetchone()
    summary = config.CASE_SUMMARY_PATH.stat().st_mtime if config.CASE_SUMMARY_PATH.exists() else 0
    prompt = files("dava").joinpath("prompt.md").read_bytes()
    raw = f"{tuple(docs)}|{chat[0] if chat else ''}|{summary}|{hashlib.sha256(prompt).hexdigest()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def key_terms(question: str) -> tuple[frozenset, frozenset, frozenset]:
    """Numbers, months and people: the details embeddings blur together."""
    folded = normalize(question)
    words = set(re.findall(r"[a-z]+", folded))
    numbers = frozenset(re.findall(r"\d+", folded))
    months = frozenset(m for m in MONTHS if any(w.startswith(m) for w in words))
    people = frozenset(p for p in PEOPLE if any(w.startswith(p) for w in words))
    return numbers, months, people


async def lookup(conn, client, question: str, version: str, span) -> dict | None:
    """Return {"id", "question", "answer", "created_at"} or None; records details on span."""
    query = await asyncio.to_thread(embed, question)  # CPU work off the event loop
    rows = conn.execute("SELECT id, question, embedding, answer, created_at FROM semcache WHERE evidence_version = ?",
                        (version,)).fetchall()
    scored = sorted(((float(np.frombuffer(r["embedding"], dtype=np.float32) @ query), r) for r in rows),
                    key=lambda x: x[0], reverse=True)
    candidates = [(s, r) for s, r in scored if s >= SHORTLIST][:MAX_CANDIDATES]
    span.meta["candidates"] = [{"id": r["id"], "score": round(s, 3), "question": r["question"]} for s, r in candidates]
    terms = key_terms(question)
    for _score, row in candidates:
        if key_terms(row["question"]) != terms:
            continue
        same, reason, usage = await _judge(client, row["question"], question)
        if usage is not None:
            span.add_usage(JUDGE_MODEL, usage)
        span.meta.setdefault("judged", []).append({"id": row["id"], "same": same, "reason": reason})
        if same:
            conn.execute("UPDATE semcache SET hits = hits + 1 WHERE id = ?", (row["id"],))
            conn.commit()
            return {"id": row["id"], "question": row["question"], "answer": row["answer"], "created_at": row["created_at"]}
    return None


async def _judge(client, cached_question: str, question: str):
    data, usage, note = await json_call(client, model=JUDGE_MODEL, instructions=JUDGE_PROMPT,
                                        text=f"Soru A: {cached_question}\nSoru B: {question}",
                                        name="same_question", schema=JUDGE_SCHEMA)
    if not data:
        return False, note, usage  # when unsure, answer fresh
    return bool(data["same"]), data.get("reason", ""), usage


async def store(conn, question: str, answer: str, model: str, version: str) -> None:
    if not answer.strip():
        return
    vector = await asyncio.to_thread(embed, question)
    # A "Yeniden yanıtla" answer replaces the earlier one for the same question
    conn.execute("DELETE FROM semcache WHERE question = ? AND evidence_version = ?", (question, version))
    conn.execute("INSERT INTO semcache(question, embedding, answer, model, evidence_version) VALUES (?,?,?,?,?)",
                 (question, vector.tobytes(), answer, model, version))
    conn.commit()
