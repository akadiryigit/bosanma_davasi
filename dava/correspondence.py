"""Messages and requests between client and lawyer.

A letter is a message ("mesaj") or a request ("talep") for documents or
information. Requests stay open until someone marks them done, usually by
replying with the requested files. Every attached file is stored under
veri/yazisma/ and indexed as evidence, so nothing shared here gets lost and
the assistant can search it like any other document.
"""
import json
import sqlite3
from urllib.parse import quote

from . import config, profiles


def letter_dict(conn: sqlite3.Connection, row: sqlite3.Row, names: dict | None = None) -> dict:
    names = names if names is not None else profiles.display_names(conn)
    ids = json.loads(row["doc_ids"])
    docs = []
    for doc_id in ids:
        d = conn.execute("SELECT id, title, kind, path FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if d:
            docs.append({"id": d["id"], "title": d["title"], "kind": d["kind"], "name": d["path"].rsplit("/", 1)[-1]})
    extra = {"docs": docs, "author_display": names.get(row["author"], row["author"]),
             "closed_by_display": names.get(row["closed_by"], row["closed_by"]) if row["closed_by"] else None}
    return {k: row[k] for k in row.keys() if k != "doc_ids"} | extra  # noqa: SIM118 (sqlite3.Row has no __iter__ over keys)


def list_letters(conn: sqlite3.Connection) -> list[dict]:
    names = profiles.display_names(conn)
    return [letter_dict(conn, r, names) for r in conn.execute("SELECT * FROM letters ORDER BY id")]


def add_letter(conn, author: str, body: str, kind: str, doc_ids: list[int], reply_to: int | None) -> int:
    status = "acik" if kind == "talep" else None
    letter_id = conn.execute(
        "INSERT INTO letters(author, body, kind, status, reply_to, doc_ids) VALUES (?,?,?,?,?,?)",
        (author, body, kind, status, reply_to, json.dumps(doc_ids)),
    ).lastrowid
    mark_seen(conn, author, letter_id)  # your own message is never "unread" for you
    conn.commit()
    return letter_id


def set_status(conn, letter_id: int, status: str, user: str) -> None:
    closed = status == "tamam"
    conn.execute("UPDATE letters SET status = ?, closed_at = CASE WHEN ? THEN datetime('now') END, "
                 "closed_by = CASE WHEN ? THEN ? END WHERE id = ? AND kind = 'talep'",
                 (status, closed, closed, user, letter_id))
    conn.commit()


def mark_seen(conn, user: str, last_id: int) -> None:
    conn.execute("INSERT INTO letters_seen(user_name, last_id) VALUES (?, ?) "
                 "ON CONFLICT(user_name) DO UPDATE SET last_id = max(last_id, excluded.last_id)", (user, last_id))
    conn.commit()


def unread_count(conn, user: str) -> int:
    seen = conn.execute("SELECT last_id FROM letters_seen WHERE user_name = ?", (user,)).fetchone()
    return conn.execute("SELECT count(*) FROM letters WHERE id > ? AND author != ?",
                        (seen["last_id"] if seen else 0, user)).fetchone()[0]


def open_requests(conn) -> int:
    return conn.execute("SELECT count(*) FROM letters WHERE kind = 'talep' AND status = 'acik'").fetchone()[0]


def whatsapp_link(conn, recipient: str, sender: str, text: str = "") -> str | None:
    """A wa.me link that opens WhatsApp with a ready-made notice (the sender presses send).
    The number comes from the recipient's own profile."""
    number = profiles.whatsapp_number(conn, recipient).lstrip("+")
    if not number:
        return None
    notice = text or f"Dava Asistanı'nda size yeni bir mesaj var ({profiles.display(conn, sender)})."
    if config.PUBLIC_URL:
        notice += f" {config.PUBLIC_URL}/#yazisma"
    return f"https://wa.me/{number}?text={quote(notice)}"


# ---------------------------------------------------------------- assistant tool

TOOL = {
    "type": "function",
    "strict": False,
    "name": "read_correspondence",
    "description": (
        "Abdulkadir ile avukatı arasındaki uygulama içi yazışmayı ve talepleri (avukatın istediği belge/bilgiler) "
        "okur. Açık talepleri, kimin ne istediğini ve hangi dosyaların paylaşıldığını görmek için kullan. "
        "Paylaşılan dosyalar belge olarak da kayıtlıdır ([B:n])."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "only_open_requests": {"type": "boolean", "description": "Yalnızca açık talepler"},
            "limit": {"type": "integer", "description": "En fazla kaç kayıt (varsayılan 40, son kayıtlardan)"},
        },
    },
}


def read_correspondence(conn, only_open_requests=False, limit=40):
    sql = "SELECT * FROM letters"
    if only_open_requests:
        sql += " WHERE kind = 'talep' AND status = 'acik'"
    rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (max(1, min(int(limit or 40), 200)),)).fetchall()[::-1]
    if not rows:
        return "Yazışma yok." if not only_open_requests else "Açık talep yok."
    out = []
    for r in rows:
        d = letter_dict(conn, r)
        tag = f"TALEP ({'açık' if r['status'] == 'acik' else 'tamamlandı'})" if r["kind"] == "talep" else "mesaj"
        files = ", ".join(f"[B:{x['id']}] {x['name']}" for x in d["docs"])
        reply = f" (#{r['reply_to']} cevabı)" if r["reply_to"] else ""
        out.append(f"#{r['id']} {r['created_at']} {d['author_display']} — {tag}{reply}: {r['body']}" + (f" | dosyalar: {files}" if files else ""))
    return "\n".join(out)
