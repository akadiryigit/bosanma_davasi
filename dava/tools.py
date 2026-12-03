"""Evidence tools the model calls while answering (OpenAI function tools).

Results are plain text, or a list of input_text / input_image / input_file
items when the model has to see a photo or a scanned page.
Every result carries the citation tag the UI turns into a clickable source:
[M:<id>] for a WhatsApp message, [B:<id> s.<page>] for a document page,
[F:<file>] for a photo / video / voice note.
"""
import base64
import io
import json
import sqlite3
from pathlib import Path

from . import config, correspondence
from .text import TOKEN, fts_query, normalize

MAX_IMAGE_SIDE = 1568

TOOLS = [
    {
        "name": "search_messages",
        "description": (
            "WhatsApp yazışmasında (Abdulkadir ile Ecenur, 15.04.2022–26.09.2026, ~110.000 mesaj) "
            "tam metin arama yapar. Türkçe karakterler ve büyük/küçük harf fark etmez; kelimeler "
            "önek olarak eşleşir (\"kardeş\" → kardeşim, kardeşine). Sonuç yoksa daha az veya farklı "
            "kelimeyle, any_term=true ile ya da tarih aralığını genişleterek tekrar dene. "
            "Bulunan bir mesajın bağlamını görmek için read_messages kullan."
        ),
        "type": "function",
        "strict": False,
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Aranacak kelimeler"},
                "sender": {"type": "string", "enum": ["Abdulkadir", "Ecenur"], "description": "Yalnızca bu kişinin mesajları"},
                "date_from": {"type": "string", "description": "YYYY-AA-GG (dahil)"},
                "date_to": {"type": "string", "description": "YYYY-AA-GG (dahil)"},
                "any_term": {"type": "boolean", "description": "true: kelimelerden herhangi biri yeter (varsayılan: hepsi)"},
                "limit": {"type": "integer", "description": "En fazla sonuç (varsayılan 30, üst sınır 100)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_messages",
        "description": (
            "WhatsApp mesajlarını kronolojik sırayla okur. Ya bir mesajın çevresini (around_id) ya da "
            "bir tarih aralığını (date_from/date_to) getirir. Bir alıntıyı kullanmadan önce bağlamını "
            "mutlaka buradan kontrol et."
        ),
        "type": "function",
        "strict": False,
        "parameters": {
            "type": "object",
            "properties": {
                "around_id": {"type": "integer", "description": "Çevresi okunacak mesajın M numarası"},
                "before": {"type": "integer", "description": "around_id öncesi mesaj sayısı (varsayılan 15)"},
                "after": {"type": "integer", "description": "around_id sonrası mesaj sayısı (varsayılan 15)"},
                "date_from": {"type": "string", "description": "YYYY-AA-GG veya YYYY-AA-GGTSS:DD"},
                "date_to": {"type": "string", "description": "YYYY-AA-GG veya YYYY-AA-GGTSS:DD"},
                "limit": {"type": "integer", "description": "Tarih aralığında en fazla mesaj (varsayılan 200, üst sınır 400)"},
            },
        },
    },
    {
        "name": "message_stats",
        "description": (
            "Belirli bir dönemde mesaj, arama ve medya sayılarını kişi bazında verir; gün gün ya da ay ay "
            "iletişim yoğunluğunu görmek için kullan (ör. ayrılık dönemleri, sesli aramalar)."
        ),
        "type": "function",
        "strict": False,
        "parameters": {
            "type": "object",
            "properties": {
                "date_from": {"type": "string", "description": "YYYY-AA-GG"},
                "date_to": {"type": "string", "description": "YYYY-AA-GG"},
                "group_by": {"type": "string", "enum": ["day", "month"], "description": "Varsayılan month"},
            },
        },
    },
    {
        "name": "list_documents",
        "description": "Dosyadaki tüm belge ve delillerin listesini (B numarası, başlık, kategori, tür, sayfa sayısı) verir.",
        "type": "function",
        "strict": False,
        "parameters": {
            "type": "object",
            "properties": {"category": {"type": "string", "description": "İsteğe bağlı kategori filtresi (kısmi eşleşme)"}},
        },
    },
    {
        "name": "search_documents",
        "description": (
            "Belgelerin (dilekçeler, raporlar, faturalar, ekstreler, bordrolar, yüklenen PDF'ler) "
            "içinde tam metin arama yapar ve eşleşen sayfaları döndürür."
        ),
        "type": "function",
        "strict": False,
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "any_term": {"type": "boolean"},
                "limit": {"type": "integer", "description": "Varsayılan 15, üst sınır 50"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_document",
        "description": (
            "Bir belgenin sayfalarını okur. Metni çıkarılamayan (taranmış) sayfalar için PDF'in kendisi "
            "gönderilir. Bir seferde en fazla 20 sayfa."
        ),
        "type": "function",
        "strict": False,
        "parameters": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "integer", "description": "B numarası"},
                "page_from": {"type": "integer", "description": "Varsayılan 1"},
                "page_to": {"type": "integer", "description": "Varsayılan page_from + 19"},
            },
            "required": ["doc_id"],
        },
    },
    {
        "name": "view_media",
        "description": (
            "WhatsApp ekindeki veya belgelerdeki bir fotoğrafı görüntüler (dosya adı mesajlarda [F:...] "
            "olarak geçer). Video ve ses kayıtları için varsa döküm metnini, yoksa dosya bilgisini verir."
        ),
        "type": "function",
        "strict": False,
        "parameters": {
            "type": "object",
            "properties": {"file": {"type": "string", "description": "Dosya adı, ör. 00000380-PHOTO-2022-05-11-09-37-12.jpg"}},
            "required": ["file"],
        },
    },
    correspondence.TOOL,
]

# Short Turkish labels the UI shows while a tool runs
LABELS = {
    "search_messages": "WhatsApp mesajları aranıyor",
    "read_messages": "Mesajlar okunuyor",
    "message_stats": "İletişim istatistikleri çıkarılıyor",
    "list_documents": "Belge listesi alınıyor",
    "search_documents": "Belgelerde aranıyor",
    "read_document": "Belge okunuyor",
    "view_media": "Medya inceleniyor",
    "read_correspondence": "Avukat yazışması okunuyor",
}


def _cap(value, default: int, maximum: int) -> int:
    try:
        return max(1, min(int(value), maximum))
    except (TypeError, ValueError):
        return default


def _fmt_message(r: sqlite3.Row) -> str:
    ts = r["ts"].replace("T", " ")
    body = r["text"]
    if r["attachment"]:
        body = f"{body} [F:{r['attachment']}]".strip()
    if r["kind"] in ("omitted", "deleted", "call"):
        body = f"({body})"
    return f"[M:{r['id']}] {ts} {r['sender']}: {body}"


def _date_bounds(date_from: str | None, date_to: str | None) -> tuple[str, str]:
    lo = date_from or "0000"
    hi = date_to or "9999"
    if len(hi) == 10:  # whole day inclusive
        hi += "T99"
    return lo, hi


def search_messages(conn, query, sender=None, date_from=None, date_to=None, any_term=False, limit=30):
    limit = _cap(limit, 30, 100)
    match = fts_query(query, bool(any_term))
    if not match:
        return "Geçerli bir arama kelimesi yok."
    lo, hi = _date_bounds(date_from, date_to)
    sql = """SELECT m.* FROM messages_fts f JOIN messages m ON m.id = f.rowid
             WHERE messages_fts MATCH ? AND m.ts >= ? AND m.ts <= ?"""
    args = [match, lo, hi]
    if sender:
        sql += " AND m.sender = ?"
        args.append(sender)
    total = conn.execute(f"SELECT count(*) FROM ({sql})", args).fetchone()[0]
    rows = conn.execute(sql + " ORDER BY m.ts LIMIT ?", args + [limit]).fetchall()
    if not rows:
        return f"Sonuç yok (sorgu: {match})."
    head = f"{total} eşleşme" + (f", ilk {limit} tanesi (kronolojik)" if total > limit else "") + ":"
    return head + "\n" + "\n".join(_fmt_message(r) for r in rows)


def read_messages(conn, around_id=None, before=15, after=15, date_from=None, date_to=None, limit=200):
    if around_id is not None:
        before, after = _cap(before, 15, 200), _cap(after, 15, 200)
        center = conn.execute("SELECT id FROM messages WHERE id <= ? ORDER BY id DESC LIMIT 1", (int(around_id),)).fetchone()
        if not center:
            return f"M:{around_id} bulunamadı."
        cid = center["id"]
        rows = conn.execute("SELECT * FROM messages WHERE id < ? ORDER BY id DESC LIMIT ?", (cid, before)).fetchall()[::-1]
        rows += conn.execute("SELECT * FROM messages WHERE id >= ? ORDER BY id LIMIT ?", (cid, after + 1)).fetchall()
    elif date_from or date_to:
        limit = _cap(limit, 200, 400)
        lo, hi = _date_bounds(date_from, date_to)
        rows = conn.execute("SELECT * FROM messages WHERE ts >= ? AND ts <= ? ORDER BY id LIMIT ?", (lo, hi, limit + 1)).fetchall()
        if len(rows) > limit:
            rows = rows[:limit]
            rows.append(None)
    else:
        return "around_id veya date_from/date_to gerekli."
    if not rows:
        return "Bu aralıkta mesaj yok."
    lines = [_fmt_message(r) if r else "… (devamı var, date_from'u son mesajın tarihinden başlatarak devam et)" for r in rows]
    return "\n".join(lines)


def message_stats(conn, date_from=None, date_to=None, group_by="month"):
    lo, hi = _date_bounds(date_from, date_to)
    width = 10 if group_by == "day" else 7
    rows = conn.execute(
        f"""SELECT substr(ts, 1, {width}) AS period, sender,
                   sum(kind='text') AS text, sum(kind='attachment') AS media, sum(kind='call') AS calls,
                   sum(kind='deleted') AS deleted
            FROM messages WHERE ts >= ? AND ts <= ? GROUP BY period, sender ORDER BY period, sender""",
        (lo, hi),
    ).fetchall()
    if not rows:
        return "Bu aralıkta mesaj yok."
    out = ["dönem | kişi | yazı | medya | arama | silinen"]
    out += [f"{r['period']} | {r['sender']} | {r['text']} | {r['media']} | {r['calls']} | {r['deleted']}" for r in rows[:400]]
    return "\n".join(out)


def _doc_line(r) -> str:
    size = f"{r['pages']} sayfa" if r["pages"] else r["kind"]
    line = f"[B:{r['id']}] {r['title']} ({size})"
    if r["description"]:
        line += f" — {r['description'][:160]}"
    if r["note"]:
        line += f" — not: {r['note']}"
    return line


def list_documents(conn, category=None):
    """Documents grouped by folder. Without a category filter, folders holding
    many photos/videos collapse to one line (keeps prompts and results short)."""
    expand_media = bool(category)
    sql, args = "SELECT * FROM documents", []
    if category:
        sql += " WHERE category LIKE ?"
        args.append(f"%{category}%")
    rows = conn.execute(sql + " ORDER BY category, title", args).fetchall()
    if not rows:
        return "Belge yok."
    out = []
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r["category"], []).append(r)
    for folder, items in groups.items():
        media = [r for r in items if r["kind"] in ("image", "video", "audio")]
        others = [r for r in items if r["kind"] not in ("image", "video", "audio")]
        out.append(f"## {folder}")
        out += [_doc_line(r) for r in others]
        if media and (expand_media or len(media) <= 8):
            out += [_doc_line(r) for r in media]
        elif media:
            kinds = ", ".join(f"{sum(r['kind'] == k for r in media)} {k}" for k in ("image", "video", "audio") if any(r["kind"] == k for r in media))
            ids = sorted(r["id"] for r in media)
            out.append(f"[B:{ids[0]}]–[B:{ids[-1]}] {len(media)} medya dosyası ({kinds}); "
                       f"listelemek için list_documents(category=\"{folder}\")")
    return "\n".join(out)


def search_documents(conn, query, any_term=False, limit=15):
    limit = _cap(limit, 15, 50)
    match = fts_query(query, bool(any_term))
    if not match:
        return "Geçerli bir arama kelimesi yok."
    rows = conn.execute(
        """SELECT d.id, d.title, p.page, p.text
           FROM doc_fts JOIN doc_pages p ON p.id = doc_fts.rowid JOIN documents d ON d.id = p.doc_id
           WHERE doc_fts MATCH ? ORDER BY rank LIMIT ?""",
        (match, limit),
    ).fetchall()
    if not rows:
        return f"Sonuç yok (sorgu: {match})."
    return "\n".join(f"[B:{r['id']} s.{r['page']}] {r['title']}: {_snippet(r['text'], query)}" for r in rows)


def _snippet(text: str, query: str, width: int = 400) -> str:
    """Cut the original text around the first query hit (the index itself stores no text)."""
    folded = normalize(text)
    hits = [folded.find(t) for t in TOKEN.findall(normalize(query))]
    hits = [h for h in hits if h >= 0]
    start = max(min(hits) - width // 3, 0) if hits else 0
    piece = " ".join(text[start:start + width].split())
    return ("… " if start else "") + piece + (" …" if start + width < len(text) else "")


def read_document(conn, doc_id, page_from=1, page_to=None):
    doc = conn.execute("SELECT * FROM documents WHERE id = ?", (int(doc_id),)).fetchone()
    if not doc:
        return f"B:{doc_id} bulunamadı."
    if doc["kind"] in ("image", "video", "audio"):
        return view_media(conn, doc["path"])
    page_from = _cap(page_from, 1, max(doc["pages"], 1))
    page_to = _cap(page_to if page_to is not None else page_from + 19, page_from + 19, page_from + 19)
    rows = conn.execute(
        "SELECT page, text FROM doc_pages WHERE doc_id = ? AND page BETWEEN ? AND ? ORDER BY page",
        (doc["id"], page_from, page_to),
    ).fetchall()
    header = f"[B:{doc['id']}] {doc['title']} ({doc['category']}, {doc['pages']} sayfa)"
    empty = [r["page"] for r in rows if len(r["text"].strip()) < 20]
    if doc["kind"] == "pdf" and empty:
        return _pdf_pages_block(doc, page_from, min(page_to, doc["pages"]), header)
    body = "\n\n".join(f"--- [B:{doc['id']} s.{r['page']}] ---\n{r['text']}" for r in rows)
    more = f"\n\n(Belge {doc['pages']} sayfa; devamı için page_from={page_to + 1})" if page_to < doc["pages"] else ""
    return f"{header}\n\n{body}{more}"


def _pdf_pages_block(doc, page_from: int, page_to: int, header: str):
    """Send scanned pages as a PDF so the model can read them visually."""
    from pypdf import PdfReader, PdfWriter
    reader = PdfReader(config.DATA_DIR / doc["path"])
    writer = PdfWriter()
    for i in range(page_from - 1, page_to):
        writer.add_page(reader.pages[i])
    buf = io.BytesIO()
    writer.write(buf)
    return [
        {"type": "input_text", "text": f"{header} — sayfa {page_from}-{page_to} taranmış görüntü olarak ekte. "
                                       f"Atıfta [B:{doc['id']} s.N] kullan (N = belgedeki sayfa numarası, ekteki 1. sayfa = {page_from})."},
        {"type": "input_file", "filename": f"B{doc['id']}_s{page_from}-{page_to}.pdf",
         "file_data": "data:application/pdf;base64," + base64.standard_b64encode(buf.getvalue()).decode()},
    ]


def resolve_media(name: str) -> Path | None:
    """Map a media reference to a real file inside DATA_DIR, refusing anything outside it."""
    name = name.strip().removeprefix("F:")
    candidates = [config.WHATSAPP_DIR / Path(name).name, config.DATA_DIR / name]
    for path in candidates:
        path = path.resolve()
        if path.is_file() and path.is_relative_to(config.DATA_DIR):
            return path
    return None


def view_media(conn, file):
    path = resolve_media(file)
    if not path:
        return f"Dosya bulunamadı: {file}"
    suffix = path.suffix.lower()
    if suffix in (".jpg", ".jpeg", ".png", ".webp", ".heic"):
        from PIL import Image, ImageOps
        if suffix == ".heic":
            import pillow_heif
            pillow_heif.register_heif_opener()
        img = ImageOps.exif_transpose(Image.open(path))
        img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=85)
        msg = conn.execute("SELECT * FROM messages WHERE attachment = ?", (path.name,)).fetchone()
        rel = path.relative_to(config.DATA_DIR).as_posix()
        doc = conn.execute("SELECT id FROM documents WHERE path = ?", (rel,)).fetchone()
        context = f"Gönderen mesaj: {_fmt_message(msg)}" if msg else f"Dosya: [B:{doc['id']}] {rel}" if doc else f"Dosya: {rel}"
        return [
            {"type": "input_image", "detail": "auto",
             "image_url": "data:image/jpeg;base64," + base64.standard_b64encode(buf.getvalue()).decode()},
            {"type": "input_text", "text": f"[F:{path.name}] {context}"},
        ]
    transcript = path.with_suffix(path.suffix + ".txt")
    if transcript.exists():
        return f"[F:{path.name}] döküm:\n{transcript.read_text(encoding='utf-8')}"
    size_mb = path.stat().st_size / 1e6
    return (f"[F:{path.name}] {size_mb:.1f} MB {suffix} dosyası. Bu kayıt için henüz döküm yok; "
            "içeriği hakkında yorum yapma, avukata dosyayı arayüzden açıp dinlemesini/izlemesini öner.")


_HANDLERS = {
    "search_messages": search_messages,
    "read_messages": read_messages,
    "message_stats": message_stats,
    "list_documents": list_documents,
    "search_documents": search_documents,
    "read_document": read_document,
    "view_media": view_media,
    "read_correspondence": correspondence.read_correspondence,
}


def run_tool(conn: sqlite3.Connection, name: str, args) -> tuple[str | list, bool]:
    """Execute a tool call; returns (content, is_error)."""
    handler = _HANDLERS.get(name)
    if handler is None:
        return f"Bilinmeyen araç: {name}", True
    # Tools are not in strict mode (they have optional parameters), so check the shape here
    if not isinstance(args, dict):
        return json.dumps({"INVALID_JSON": json.dumps(args, ensure_ascii=False)}), True
    schema = next(t["parameters"] for t in TOOLS if t["name"] == name)
    allowed = schema["properties"].keys()
    missing = [k for k in schema.get("required", []) if k not in args]
    unknown = [k for k in args if k not in allowed]
    if missing or unknown:
        return f"Geçersiz parametre. Eksik: {missing}, tanımsız: {unknown}", True
    try:
        return handler(conn, **args), False
    except (TypeError, ValueError, sqlite3.Error) as e:
        return f"Araç hatası: {e}", True
