"""Web app: login, chat, source viewer, evidence upload.

    uvicorn dava.web:app --port 8000
"""
import asyncio
import base64
import json
import logging
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import audit, config, correspondence, media, monitoring, profiles, semcache
from .agent import answer, assistant_text, load_turns
from .db import connect
from .ingest import KINDS, index_document
from .router import TIERS
from .tools import LABELS, resolve_media
from .users import verify

if len(config.SESSION_SECRET) < 32:
    raise SystemExit("SESSION_SECRET .env içinde en az 32 karakter olmalı (bkz. .env.example).")

log = logging.getLogger("dava")
STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 30 * 1024 * 1024        # files attached to a chat message
MAX_EVIDENCE = 1024 * 1024 * 1024    # evidence uploads (videos can be large)
INLINE_PDF_LIMIT = 20 * 1024 * 1024  # larger PDFs are indexed and read page by page instead
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Load the cache's embedding model off the event loop, so the first
    # question doesn't freeze the server for ~15 seconds.
    warmup = asyncio.create_task(asyncio.to_thread(semcache.warm_up))
    yield
    warmup.cancel()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(
    SessionMiddleware, secret_key=config.SESSION_SECRET, session_cookie="dava_oturum",
    max_age=14 * 24 * 3600, same_site="strict", https_only=config.COOKIE_SECURE,
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

# One connection, used only from the event loop thread (all handlers are async)
conn = connect()


def current_user(request: Request) -> str:
    user = request.session.get("user")
    # Re-check the account on every request: removing a user ends their sessions at once
    if not user or not conn.execute("SELECT 1 FROM users WHERE name = ?", (user,)).fetchone():
        if user:  # a session of an account that has been removed
            audit.log(conn, "oturum_reddedildi", user, request=request)
        request.session.clear()
        raise HTTPException(401, "Giriş gerekli")
    return user


def current_admin(request: Request) -> str:
    user = current_user(request)
    if user not in config.ADMIN_USERS:
        raise HTTPException(403, "Bu sayfa yalnızca yöneticiler içindir")
    return user


def conversation_or_404(conv_id: int):
    row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Sohbet bulunamadı")
    return row


# ---------------------------------------------------------------- pages / auth

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/giris")
    return FileResponse(STATIC / "index.html")


@app.get("/giris", response_class=HTMLResponse)
async def login_page():
    return FileResponse(STATIC / "giris.html")


@app.post("/giris")
async def login(request: Request, name: str = Form(...), password: str = Form(...)):
    if verify(conn, name.strip(), password):
        request.session["user"] = name.strip()
        audit.log(conn, "giris", name.strip(), request=request)
        return RedirectResponse("/", status_code=303)
    audit.log(conn, "giris_hatali", name.strip()[:60], request=request)
    await asyncio.sleep(1.5)  # slow down password guessing
    return RedirectResponse("/giris?hata=1", status_code=303)


@app.post("/cikis")
async def logout(request: Request):
    if request.session.get("user"):
        audit.log(conn, "cikis", request.session["user"], request=request)
    request.session.clear()
    return RedirectResponse("/giris", status_code=303)


@app.get("/api/ben")
async def me(user: str = Depends(current_user)):
    p = profiles.get(conn, user)
    return {"user": user, "admin": p["admin"], "display": p["display"], "title": p["title"]}


# ---------------------------------------------------------------- own profile

@app.get("/api/profil")
async def profile(user: str = Depends(current_user)):
    return profiles.get(conn, user)


@app.post("/api/profil")
async def profile_update(request: Request, display_name: str = Form(""), title: str = Form(""), phone: str = Form(""),
                         email: str = Form(""), user: str = Depends(current_user)):
    before = profiles.get(conn, user)
    fields = {"display_name": display_name, "title": title, "phone": phone, "email": email}
    updated, errors = profiles.update(conn, user, fields)
    if errors:
        raise HTTPException(422, {"errors": errors})
    changed = [k for k in profiles.FIELDS if before[k] != updated[k]]
    if changed:
        audit.log(conn, "profil_guncellendi", user, ", ".join(changed), request)  # which fields, not the values
    return updated


@app.post("/api/profil/sifre")
async def password_change(request: Request, current: str = Form(...), new: str = Form(...), repeat: str = Form(...),
                          user: str = Depends(current_user)):
    error = profiles.change_password(conn, user, current, new, repeat)
    if error:
        audit.log(conn, "sifre_hatali", user, error, request)
        if error == "Mevcut şifre yanlış.":
            await asyncio.sleep(1.5)  # same brake as the login form
        raise HTTPException(422, error)
    audit.log(conn, "sifre_degisti", user, request=request)
    return {"ok": True}


@app.get("/api/profil/verilerim")
async def my_data(user: str = Depends(current_user)):
    return profiles.my_data(conn, user)


# ---------------------------------------------------------------- monitoring

@app.get("/izleme", response_class=HTMLResponse)
async def monitoring_page(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/giris")
    current_admin(request)
    return FileResponse(STATIC / "izleme.html")


@app.get("/api/izleme/ozet")
async def monitoring_summary(days: int = 30, admin: str = Depends(current_admin)):
    return monitoring.summary(conn, max(7, min(days, 90)))


@app.get("/api/izleme/izler")
async def monitoring_traces(limit: int = 50, offset: int = 0, user: str = "", tier: str = "", status: str = "",
                            q: str = "", days: int = 0, admin: str = Depends(current_admin)):
    return monitoring.traces(conn, limit=limit, offset=offset, user=user or None, tier=tier or None,
                             status=status or None, q=q or None, days=days or None)


@app.get("/api/izleme/denetim")
async def monitoring_access_log(limit: int = 100, offset: int = 0, user: str = "", event: str = "", q: str = "",
                                days: int = 0, admin: str = Depends(current_admin)):
    return monitoring.access_log(conn, limit=limit, offset=offset, user=user or None, event=event or None,
                                 q=q or None, days=days or None)


@app.get("/api/izleme/sistem")
async def monitoring_system(admin: str = Depends(current_admin)):
    return monitoring.system(conn)


@app.get("/api/izleme/izler/{trace_id}")
async def monitoring_trace(trace_id: int, admin: str = Depends(current_admin)):
    trace = conn.execute("SELECT * FROM traces WHERE id = ?", (trace_id,)).fetchone()
    if not trace:
        raise HTTPException(404)
    spans = conn.execute("SELECT * FROM spans WHERE trace_id = ? ORDER BY id", (trace_id,)).fetchall()
    return {"trace": dict(trace), "spans": [dict(s) for s in spans]}


# ---------------------------------------------------------------- conversations
# Both users see all conversations: the lawyer and the client work on one case.

@app.get("/api/sohbetler")
async def list_conversations(user: str = Depends(current_user)):
    rows = conn.execute("SELECT id, title, user_name, updated_at FROM conversations ORDER BY updated_at DESC").fetchall()
    names = profiles.display_names(conn)
    return [dict(r) | {"user_display": names.get(r["user_name"], r["user_name"])} for r in rows]


@app.post("/api/sohbetler")
async def create_conversation(user: str = Depends(current_user)):
    conv_id = conn.execute("INSERT INTO conversations(user_name, title) VALUES (?, ?)", (user, "Yeni sohbet")).lastrowid
    conn.commit()
    return {"id": conv_id}


@app.delete("/api/sohbetler/{conv_id}")
async def delete_conversation(conv_id: int, request: Request, user: str = Depends(current_user)):
    conv = conversation_or_404(conv_id)
    audit.log(conn, "sohbet_silindi", user, f"#{conv_id} {conv["title"]}", request)
    conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
    conn.commit()
    return {"ok": True}


@app.get("/api/sohbetler/{conv_id}")
async def get_conversation(conv_id: int, user: str = Depends(current_user)):
    """History shaped for display: one bubble per user message / per full answer."""
    conv = conversation_or_404(conv_id)
    names = profiles.display_names(conn)  # older turns carry the login name
    bubbles = []
    for role, items in load_turns(conn, conv_id):
        if role == "tool":
            continue
        if role == "user":
            parts = items[0]["content"]
            text = "\n".join(p["text"] for p in parts if p.get("type") == "input_text")
            author = re.match(r"^\[Yazan: ([^\]]*)\]", text)
            uploaded = re.search(r"^Yüklenen dosyalar dosyaya kaydedildi: (.*)$", text, re.M)
            files = re.findall(r"\[B:\d+\] ([^,]+)", uploaded.group(1)) if uploaded else []
            text = re.sub(r"^\[Yazan: [^\]]*\]\n?(Yüklenen dosyalar[^\n]*\n?)?", "", text)
            bubbles.append({"role": "user", "text": text, "files": files, "author": names.get(author.group(1), author.group(1)) if author else ""})
            continue
        if not bubbles or bubbles[-1]["role"] != "assistant":
            bubbles.append({"role": "assistant", "text": "", "tools": []})
        bubbles[-1]["text"] += assistant_text(items)
        for item in items:
            if item.get("type") == "function_call":
                bubbles[-1]["tools"].append(LABELS.get(item["name"], item["name"]))
            elif item.get("type") == "web_search_call":
                bubbles[-1]["tools"].append("Mevzuat / içtihat aranıyor")
    return {"id": conv["id"], "title": conv["title"], "messages": bubbles}


def _save_upload(upload: UploadFile, limit: int, folder: Path | None = None) -> Path:
    """Stream an upload into folder (default veri/yuklemeler) without holding it all in memory."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe = re.sub(r"[^\w.\-]+", "_", Path(upload.filename or "dosya").name)
    path = (folder or config.UPLOAD_DIR) / f"{stamp}_{safe}"
    path.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    with path.open("wb") as out:
        while chunk := upload.file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                out.close()
                path.unlink()
                raise HTTPException(413, f"{upload.filename}: dosya {limit // 2**20} MB sınırını aşıyor")
            out.write(chunk)
    return path


def _index_upload(path: Path, note: str) -> int:
    """Index an uploaded file; if identical evidence already exists, drop the new copy."""
    doc_id = index_document(conn, path, note=note)
    kept = conn.execute("SELECT path FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if kept and kept["path"] != path.relative_to(config.DATA_DIR).as_posix():
        path.unlink()
    return doc_id


@app.post("/api/sohbetler/{conv_id}/mesaj")
async def send_message(
    conv_id: int,
    request: Request,
    text: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    mode: str = Form("otomatik"),
    fresh: bool = Form(False),
    user: str = Depends(current_user),
):
    conv = conversation_or_404(conv_id)
    if mode not in ("otomatik", *TIERS):
        raise HTTPException(422, "Geçersiz mod")
    content: list[dict] = []
    notes = []
    for upload in files:
        suffix = Path(upload.filename or "").suffix.lower()
        if suffix not in KINDS:
            raise HTTPException(415, f"{upload.filename}: desteklenmeyen dosya türü")
        path = _save_upload(upload, MAX_UPLOAD)
        data = path.read_bytes()
        doc_id = _index_upload(path, note=f"{user} tarafından sohbette yüklendi")
        notes.append(f"[B:{doc_id}] {upload.filename}")
        audit.log(conn, "sohbet_dosyasi", user, f"B{doc_id} {upload.filename} (sohbet #{conv_id})", request)
        b64 = base64.standard_b64encode(data).decode()
        if suffix == ".pdf" and len(data) <= INLINE_PDF_LIMIT:
            content.append({"type": "input_file", "filename": upload.filename or "belge.pdf",
                            "file_data": f"data:application/pdf;base64,{b64}"})
        elif suffix in IMAGE_TYPES:
            content.append({"type": "input_image", "detail": "auto",
                            "image_url": f"data:{IMAGE_TYPES[suffix]};base64,{b64}"})
    header = f"[Yazan: {profiles.display(conn, user)}]"
    if notes:
        header += "\nYüklenen dosyalar dosyaya kaydedildi: " + ", ".join(notes)
    content.append({"type": "input_text", "text": f"{header}\n{text}".strip()})

    if conv["title"] == "Yeni sohbet":
        title = (text.strip() or (notes[0] if notes else "Sohbet")).splitlines()[0][:70]
        conn.execute("UPDATE conversations SET title = ? WHERE id = ?", (title, conv_id))
        conn.commit()

    async def events():
        try:
            async for event in answer(conn, conv_id, content, user=user, question=text,
                                      has_files=bool(files), mode=mode, fresh=fresh):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception as e:  # surface anything unexpected in the chat instead of a silent stop
            log.exception("answer failed")
            hint = " (OPENAI_API_KEY .env içinde ayarlı mı?)" if "api_key" in str(e).lower() else ""
            event = {"t": "error", "v": f"Beklenmeyen hata: {e}{hint}"}
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- sources

@app.get("/api/mesaj/{msg_id}")
async def message_context(msg_id: int, n: int = 12, user: str = Depends(current_user)):
    n = max(1, min(n, 100))
    before = conn.execute("SELECT * FROM messages WHERE id < ? ORDER BY id DESC LIMIT ?", (msg_id, n)).fetchall()[::-1]
    after = conn.execute("SELECT * FROM messages WHERE id >= ? ORDER BY id LIMIT ?", (msg_id, n + 1)).fetchall()
    return {"focus": msg_id, "messages": [dict(r) for r in before + after]}


@app.get("/api/rehber")
async def evidence_guide(user: str = Depends(current_user)):
    path = config.EVIDENCE_GUIDE_PATH
    return {"markdown": path.read_text(encoding="utf-8") if path.exists() else "Delil rehberi henüz yok."}


@app.get("/api/belgeler")
async def documents(user: str = Depends(current_user)):
    """All documents with what the explorer needs to group, sort and filter."""
    rows = conn.execute("""SELECT id, path, title, category, kind, pages, mtime, added_at, note,
                                  substr(description, 1, 240) AS description
                           FROM documents ORDER BY category, title""").fetchall()
    out = []
    for r in rows:
        item = dict(r)
        try:
            item["size"] = (config.DATA_DIR / r["path"]).stat().st_size
        except OSError:
            item["size"] = None
        item["name"] = r["path"].rsplit("/", 1)[-1]
        out.append(item)
    return out


UPLOAD_ROOTS = ("drive", "yuklemeler")
_SEGMENT = re.compile(r"^[\w .\-()&]+$")


def evidence_folder(folder: str) -> Path:
    """Validate an upload folder chosen in the UI: inside drive/ or yuklemeler/, no tricks."""
    parts = [p.strip() for p in folder.replace("\\", "/").split("/") if p.strip()]
    if not parts or parts[0] not in UPLOAD_ROOTS or any(p in (".", "..") or not _SEGMENT.match(p) for p in parts):
        raise HTTPException(422, "Geçersiz klasör")
    path = config.DATA_DIR.joinpath(*parts).resolve()
    if not path.is_relative_to(config.DATA_DIR):
        raise HTTPException(422, "Geçersiz klasör")
    path.mkdir(parents=True, exist_ok=True)
    return path


@app.get("/api/belgeler/{doc_id}")
async def document(doc_id: int, user: str = Depends(current_user)):
    doc = conn.execute("SELECT id, path, title, category, kind, pages, note, description FROM documents WHERE id = ?",
                       (doc_id,)).fetchone()
    if not doc:
        raise HTTPException(404, "Belge bulunamadı")
    return dict(doc)


@app.get("/dosya/belge/{doc_id}")
async def document_file(doc_id: int, request: Request, user: str = Depends(current_user)):
    doc = conn.execute("SELECT path, title FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not doc:
        raise HTTPException(404)
    path = (config.DATA_DIR / doc["path"]).resolve()
    if not path.is_relative_to(config.DATA_DIR) or not path.is_file():
        raise HTTPException(404)
    audit.log_once(conn, "dosya_acildi", user, f"B{doc_id} {doc["title"]}", request)
    return FileResponse(path, content_disposition_type="inline")


@app.get("/dosya/oynat/{doc_id}")
async def play_video(doc_id: int, request: Request, user: str = Depends(current_user)):
    """Video in a browser-playable MP4 container (seeking works through HTTP range requests)."""
    doc = conn.execute("SELECT path, kind, title FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not doc or doc["kind"] != "video":
        raise HTTPException(404)
    source = (config.DATA_DIR / doc["path"]).resolve()
    if not source.is_relative_to(config.DATA_DIR) or not source.is_file():
        raise HTTPException(404)
    try:
        playable = await asyncio.to_thread(media.playable_video, doc_id, source)
    except Exception as e:  # unreadable or exotic file: offer the original for download instead
        log.warning("preview failed for %s: %s", source, e)
        raise HTTPException(415, "Video tarayıcıda oynatılamıyor; dosyayı indirip açın.") from e
    audit.log_once(conn, "video_izlendi", user, f"B{doc_id} {doc["title"]}", request)
    return FileResponse(playable, media_type="video/mp4", content_disposition_type="inline")


@app.get("/dosya/medya/{name:path}")
async def media_file(name: str, user: str = Depends(current_user)):
    path = resolve_media(name)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, content_disposition_type="inline")


@app.post("/api/delil")
async def add_evidence(request: Request, files: list[UploadFile] = File(...), note: str = Form(""),
                       folder: str = Form("yuklemeler"), user: str = Depends(current_user)):
    """Add new evidence into a folder of the evidence tree; it becomes searchable immediately."""
    target = evidence_folder(folder)
    for upload in files:
        if Path(upload.filename or "").suffix.lower() not in KINDS:
            raise HTTPException(415, f"{upload.filename}: desteklenmeyen dosya türü")
    added = []
    for upload in files:
        path = _save_upload(upload, MAX_EVIDENCE, target)
        added.append(_index_upload(path, note=note or f"{user} tarafından eklendi"))
        audit.log(conn, "yukleme", user, f"B{added[-1]} {upload.filename} → {folder}", request)
    return {"ids": added}


# ---------------------------------------------------------------- correspondence with the lawyer

@app.get("/api/yazisma")
async def correspondence_list(user: str = Depends(current_user)):
    letters = correspondence.list_letters(conn)
    return {"letters": letters, "unread": correspondence.unread_count(conn, user),
            "open_requests": correspondence.open_requests(conn),
            "whatsapp_contacts": profiles.whatsapp_contacts(conn, user)}


@app.get("/api/yazisma/ozet")
async def correspondence_summary(user: str = Depends(current_user)):
    """Small payload for the sidebar badge, polled every minute."""
    return {"unread": correspondence.unread_count(conn, user), "open_requests": correspondence.open_requests(conn)}


@app.post("/api/yazisma")
async def correspondence_send(
    request: Request,
    body: str = Form(""),
    kind: str = Form("mesaj"),
    reply_to: int | None = Form(None),
    close_request: bool = Form(False),
    files: list[UploadFile] = File(default=[]),
    user: str = Depends(current_user),
):
    if kind not in ("mesaj", "talep"):
        raise HTTPException(422, "Geçersiz tür")
    if not body.strip() and not files:
        raise HTTPException(422, "Mesaj boş")
    if reply_to is not None and not conn.execute("SELECT 1 FROM letters WHERE id = ?", (reply_to,)).fetchone():
        raise HTTPException(404, "Cevaplanan mesaj bulunamadı")
    for upload in files:
        if Path(upload.filename or "").suffix.lower() not in KINDS:
            raise HTTPException(415, f"{upload.filename}: desteklenmeyen dosya türü")
    folder = config.CORRESPONDENCE_DIR / datetime.now().strftime("%Y-%m")
    folder.mkdir(parents=True, exist_ok=True)
    doc_ids = [_index_upload(_save_upload(u, MAX_EVIDENCE, folder), note=f"Yazışma: {user} paylaştı") for u in files]
    letter_id = correspondence.add_letter(conn, user, body.strip(), kind, doc_ids, reply_to)
    if close_request and reply_to is not None:
        correspondence.set_status(conn, reply_to, "tamam", user)
    files_note = f", {len(doc_ids)} dosya" if doc_ids else ""
    audit.log(conn, "yazisma", user, f"#{letter_id} {kind}{files_note}" + (f", #{reply_to} tamamlandı" if close_request else ""), request)
    return {"id": letter_id, "doc_ids": doc_ids}


@app.post("/api/yazisma/{letter_id}/durum")
async def correspondence_status(letter_id: int, request: Request, status: str = Form(...),
                                user: str = Depends(current_user)):
    if status not in ("acik", "tamam"):
        raise HTTPException(422, "Geçersiz durum")
    correspondence.set_status(conn, letter_id, status, user)
    audit.log(conn, "talep_durumu", user, f"#{letter_id} → {status}", request)
    return {"ok": True}


@app.post("/api/yazisma/okundu")
async def correspondence_seen(last_id: int = Form(...), user: str = Depends(current_user)):
    correspondence.mark_seen(conn, user, last_id)
    return {"ok": True}


@app.get("/api/yazisma/whatsapp")
async def correspondence_whatsapp(to: str, user: str = Depends(current_user)):
    link = correspondence.whatsapp_link(conn, to, user)
    if not link:
        raise HTTPException(404, "Bu kişi profiline WhatsApp numarası eklememiş")
    return {"url": link}
