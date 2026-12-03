"""Load evidence into the database.

    python -m dava.ingest            # import everything new or changed
    python -m dava.ingest --full     # wipe and rebuild the index

Re-running is cheap: the chat is only re-parsed when _chat.txt changes, and
documents are only re-read when their file modification time changes.
"""
import argparse
import hashlib
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from . import config
from .db import connect
from .text import normalize

# ---------------------------------------------------------------- WhatsApp

_LINE = re.compile(r"^\[(\d{2})\.(\d{2})\.(\d{2}), (\d{2}:\d{2}:\d{2})\] ([^:]+): (.*)$")
_ATTACHED = re.compile(r"<attached: ([^>]+)>")
_SENDERS = {"abdulkadir": "Abdulkadir", "ecenur": "Ecenur"}


def _sender(raw: str) -> str:
    return _SENDERS.get(normalize(raw).split()[0], raw.strip())


def _kind(text: str, attachment: str | None) -> str:
    if attachment:
        return "attachment"
    low = text.lower()
    if low.endswith(" omitted"):
        return "omitted"
    if "deleted this message" in low or low == "this message was deleted.":
        return "deleted"
    if re.match(r"^(missed )?(voice|video) call", low):
        return "call"
    if "end-to-end encrypted" in low:
        return "system"
    return "text"


def parse_chat(path: Path):
    """Yield (id, ts, sender, kind, text, attachment); id is the starting line number."""
    current = None
    with path.open(encoding="utf-8") as f:
        for lineno, raw in enumerate(f, start=1):
            line = raw.rstrip("\r\n").replace("‎", "").replace(" ", " ")
            m = _LINE.match(line)
            if not m:
                if current is not None:  # continuation of a multi-line message
                    current[4] += "\n" + line
                continue
            if current is not None:
                yield _finish(current)
            dd, mm, yy, hms, who, body = m.groups()
            ts = f"20{yy}-{mm}-{dd}T{hms}"
            current = [lineno, ts, _sender(who), None, body, None]
    if current is not None:
        yield _finish(current)


def _finish(row):
    text = row[4]
    att = _ATTACHED.search(text)
    attachment = att.group(1).strip() if att else None
    if att:
        text = _ATTACHED.sub("", text).strip()
    row[3], row[4], row[5] = _kind(text, attachment), text, attachment
    return tuple(row)


def import_whatsapp(conn: sqlite3.Connection, full: bool) -> None:
    chat = config.WHATSAPP_DIR / "_chat.txt"
    if not chat.exists():
        print(f"WhatsApp: {chat} yok, atlandı")
        return
    mtime = str(chat.stat().st_mtime)
    state = conn.execute("SELECT value FROM meta WHERE key='chat_mtime'").fetchone()
    if not full and state and state[0] == mtime:
        print("WhatsApp: değişiklik yok")
        return
    conn.execute("DELETE FROM messages")
    conn.execute("DELETE FROM messages_fts")
    n = 0
    for row in parse_chat(chat):
        conn.execute("INSERT INTO messages VALUES (?,?,?,?,?,?)", row)
        searchable = f"{row[4]} {row[5] or ''}"
        conn.execute("INSERT INTO messages_fts(rowid, norm) VALUES (?, ?)", (row[0], normalize(searchable)))
        n += 1
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('chat_mtime', ?)", (mtime,))
    conn.commit()
    print(f"WhatsApp: {n} mesaj içe aktarıldı")


# ---------------------------------------------------------------- Documents

KINDS = {
    ".pdf": "pdf", ".jpg": "image", ".jpeg": "image", ".png": "image", ".webp": "image",
    ".heic": "image", ".mp4": "video", ".mov": "video", ".mkv": "video", ".opus": "audio", ".m4a": "audio",
    ".mp3": "audio", ".ogg": "audio", ".wav": "audio", ".xlsx": "sheet", ".docx": "docx",
    ".md": "text", ".txt": "text", ".csv": "text",
}


def _extract_pages(path: Path, kind: str) -> list[str]:
    """Return text per page (one entry for non-paged formats, none for media)."""
    if kind == "pdf":
        from pypdf import PdfReader
        try:
            return [(p.extract_text() or "") for p in PdfReader(path).pages]
        except Exception as e:  # damaged or encrypted PDF: keep it listed, unsearchable
            print(f"  ! {path.name}: {e}")
            return []
    if kind == "sheet":
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        out = []
        for ws in wb.worksheets:
            rows = ["\t".join("" if c is None else str(c) for c in r) for r in ws.iter_rows(values_only=True)]
            out.append(f"# {ws.title}\n" + "\n".join(rows))
        return out
    if kind == "docx":
        from docx import Document
        return ["\n".join(p.text for p in Document(path).paragraphs)]
    if kind == "text":
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix.lower() == ".md" and len(text) > 3000:
            # One page per "## " section, so a search hit loads one section, not the whole file
            sections = re.split(r"\n(?=## )", text)
            return [s for s in sections if s.strip()]
        return [text]
    return []


def _category(rel: Path) -> str:
    """The folder the file sits in, e.g. drive/Deliller/Mali_Durum_Belgleri/Aylık_Giderler."""
    return rel.parent.as_posix()


def _title(path: Path) -> str:
    """Readable title: without the upload timestamp prefix (20261027-225600_), underscores as spaces."""
    return re.sub(r"^\d{8}-\d{6}_", "", path.stem).replace("_", " ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def index_document(conn: sqlite3.Connection, path: Path, note: str = "") -> int:
    """Insert or refresh one document; returns its id (or the id of an identical copy)."""
    rel = path.relative_to(config.DATA_DIR)
    kind = KINDS[path.suffix.lower()]
    mtime = path.stat().st_mtime
    row = conn.execute("SELECT id, mtime FROM documents WHERE path=?", (str(rel.as_posix()),)).fetchone()
    if row and row["mtime"] == mtime:
        return row["id"]
    sha = _sha256(path)
    twin = conn.execute("SELECT id, path FROM documents WHERE sha256 = ? AND path != ?", (sha, rel.as_posix())).fetchone()
    if twin and not row:
        print(f"  = {rel.as_posix()} aynısı zaten var: [B:{twin['id']}] {twin['path']}")
        return twin["id"]
    pages = _extract_pages(path, kind)
    if row:
        doc_id = row["id"]
        _drop_pages(conn, doc_id)
        conn.execute("UPDATE documents SET pages=?, mtime=?, sha256=?, description='' WHERE id=?",
                     (len(pages), mtime, sha, doc_id))
    else:
        doc_id = conn.execute(
            "INSERT INTO documents(path, title, category, kind, pages, mtime, note, sha256) VALUES (?,?,?,?,?,?,?,?)",
            (rel.as_posix(), _title(path), _category(rel), kind, len(pages), mtime, note, sha),
        ).lastrowid
    for i, text in enumerate(pages, start=1):
        pid = conn.execute("INSERT INTO doc_pages(doc_id, page, text) VALUES (?,?,?)", (doc_id, i, text)).lastrowid
        conn.execute("INSERT INTO doc_fts(rowid, norm) VALUES (?, ?)", (pid, normalize(f"{path.stem} {text}")))
    if not pages:  # media and unreadable files stay findable by name
        pid = conn.execute("INSERT INTO doc_pages(doc_id, page, text) VALUES (?,?,?)", (doc_id, 0, "")).lastrowid
        conn.execute("INSERT INTO doc_fts(rowid, norm) VALUES (?, ?)", (pid, normalize(path.stem)))
    conn.commit()
    print(f"  + [B:{doc_id}] {rel.as_posix()} ({kind}, {len(pages)} sayfa)")
    return doc_id


def _drop_pages(conn: sqlite3.Connection, doc_id: int) -> None:
    for (pid,) in conn.execute("SELECT id FROM doc_pages WHERE doc_id=?", (doc_id,)).fetchall():
        conn.execute("DELETE FROM doc_fts WHERE rowid=?", (pid,))
    conn.execute("DELETE FROM doc_pages WHERE doc_id=?", (doc_id,))


def import_documents(conn: sqlite3.Connection) -> None:
    seen = set()
    for root in config.DOCUMENT_ROOTS:
        base = config.DATA_DIR / root
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix.lower() in KINDS:
                # The working-file images are copies of evidence already inside the PDFs
                if "05_Calisma_Dosyalari/img" in path.as_posix():
                    continue
                seen.add(path.relative_to(config.DATA_DIR).as_posix())
                index_document(conn, path)
    for row in conn.execute("SELECT id, path FROM documents").fetchall():
        if row["path"] not in seen:
            _drop_pages(conn, row["id"])
            conn.execute("DELETE FROM documents WHERE id=?", (row["id"],))
            print(f"  - [B:{row['id']}] {row['path']} (dosya silinmiş)")
    conn.commit()
    total = conn.execute("SELECT count(*) FROM documents").fetchone()[0]
    print(f"Belgeler: toplam {total}")


def ensure_case_summary() -> None:
    """Seed the editable case summary from the claude.ai backup on first run."""
    if config.CASE_SUMMARY_PATH.exists():
        return
    seed = config.DATA_DIR / "calisma_yedegi" / "00_BENI_OKU_Proje_Ozeti.md"
    if seed.exists():
        shutil.copy(seed, config.CASE_SUMMARY_PATH)
        print(f"Dava özeti oluşturuldu: {config.CASE_SUMMARY_PATH}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--full", action="store_true", help="indeksi sıfırdan oluştur")
    args = ap.parse_args()
    conn = connect()
    if args.full:
        conn.executescript("DELETE FROM doc_fts; DELETE FROM doc_pages; DELETE FROM documents;")
    started = datetime.now()
    ensure_case_summary()
    import_whatsapp(conn, args.full)
    import_documents(conn)
    print(f"Bitti ({(datetime.now() - started).seconds} sn)")


if __name__ == "__main__":
    main()
