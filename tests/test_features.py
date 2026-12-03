"""Documents explorer, video playback, uploads into folders, lawyer correspondence."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dava import config, correspondence, media, tools
from dava.users import hash_password

from .fake_api import FakeClient, response, text


@pytest.fixture()
def web(conn):
    from dava import llm, web
    web.conn = conn
    for name in ("abdulkadir", "avukat"):
        conn.execute("INSERT OR REPLACE INTO users(name, pw_hash) VALUES (?, ?)", (name, hash_password(f"{name}-sifre-123456")))
    conn.commit()
    llm._client = FakeClient(verdicts=[{"tier": "hizli", "reason": "t"}] * 5, replies=[response([text("ok")])] * 5)
    return web


def client_for(web, name):
    c = TestClient(web.app)
    r = c.post("/giris", data={"name": name, "password": f"{name}-sifre-123456"}, follow_redirects=False)
    assert r.headers["location"] == "/"
    return c


def make_video(path: Path, container: str):
    """One-second H.264/AAC test clip in the given container (like the iPhone MOVs)."""
    ff = media._ffmpeg()
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-f", container, str(path)], check=True)


# ------------------------------------------------------------------ documents

def test_document_list_has_explorer_fields(web):
    c = client_for(web, "abdulkadir")
    docs = c.get("/api/belgeler").json()
    kira = next(d for d in docs if d["title"] == "Kira Sozlesmesi")
    assert kira["category"] == "drive/Deliller/Mali" and kira["name"] == "Kira_Sozlesmesi.md"
    assert kira["size"] > 0 and kira["mtime"] > 0 and kira["added_at"]


def test_upload_into_chosen_folder_and_folder_validation(web, data_dir):
    c = client_for(web, "abdulkadir")
    r = c.post("/api/delil", data={"folder": "drive/Deliller/Yeni Klasör", "note": "test"},
               files={"files": ("not.txt", b"yeni delil metni", "text/plain")})
    assert r.status_code == 200
    doc = next(d for d in c.get("/api/belgeler").json() if d["id"] == r.json()["ids"][0])
    assert doc["category"] == "drive/Deliller/Yeni Klasör"
    assert (data_dir / "drive/Deliller/Yeni Klasör").is_dir()
    for bad in ["../dışarı", "drive/../../etc", "/etc", "whatsapp", "rehber", "drive/a/../../x", "drive/<script>"]:
        r = c.post("/api/delil", data={"folder": bad}, files={"files": ("x.txt", b"x", "text/plain")})
        assert r.status_code == 422, bad
    # no folder given: the default "yuklemeler" folder is used
    r = c.post("/api/delil", data={"folder": ""}, files={"files": ("y.txt", b"y", "text/plain")})
    doc = next(d for d in c.get("/api/belgeler").json() if d["id"] == r.json()["ids"][0])
    assert doc["category"] == "yuklemeler"


def test_videos_play_in_the_browser_with_seeking(web, data_dir, conn):
    from dava import ingest
    folder = data_dir / "drive" / "Deliller" / "Video"
    folder.mkdir(parents=True, exist_ok=True)
    make_video(folder / "klip.mov", "mov")
    make_video(folder / "kayit.mkv", "matroska")
    ingest.import_documents(conn)
    c = client_for(web, "abdulkadir")
    for name in ("klip", "kayit"):
        doc_id = conn.execute("SELECT id FROM documents WHERE title = ?", (name,)).fetchone()["id"]
        r = c.get(f"/dosya/oynat/{doc_id}")
        assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
        assert r.content[4:8] == b"ftyp"  # MP4 container
        part = c.get(f"/dosya/oynat/{doc_id}", headers={"Range": "bytes=0-99"})
        assert part.status_code == 206 and len(part.content) == 100  # seeking works
        assert (config.PREVIEW_DIR / f"{doc_id}.mp4").exists()
    # the original evidence file is untouched
    assert (folder / "klip.mov").read_bytes()[4:8] == b"ftyp" and (folder / "kayit.mkv").exists()
    # non-videos are refused
    kira = conn.execute("SELECT id FROM documents WHERE title = 'Kira Sozlesmesi'").fetchone()["id"]
    assert c.get(f"/dosya/oynat/{kira}").status_code == 404


# ------------------------------------------------------------------ correspondence

def test_messages_requests_files_and_unread(web, conn, monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_NUMBERS", {"avukat": "+905321112233", "abdulkadir": "+491701112233"})
    monkeypatch.setattr(config, "PUBLIC_URL", "https://dava.example")
    lawyer, client = client_for(web, "avukat"), client_for(web, "abdulkadir")

    # the lawyer asks for a document
    r = lawyer.post("/api/yazisma", data={"body": "Eylül 2026 bordrosunu gönderir misiniz?", "kind": "talep"})
    req_id = r.json()["id"]
    assert client.get("/api/yazisma/ozet").json() == {"unread": 1, "open_requests": 1}
    assert lawyer.get("/api/yazisma/ozet").json()["unread"] == 0  # own message

    # the client answers with the file and closes the request in one step
    r = client.post("/api/yazisma", data={"body": "Ektedir.", "reply_to": str(req_id), "close_request": "true"},
                    files={"files": ("bordro_eylul.txt", "Eylül 2026 net 3.875,40 €".encode(), "text/plain")})
    assert r.status_code == 200
    doc_id = r.json()["doc_ids"][0]
    data = client.get("/api/yazisma").json()
    request = next(l for l in data["letters"] if l["id"] == req_id)
    assert request["status"] == "tamam" and request["closed_by"] == "abdulkadir"
    assert data["open_requests"] == 0
    reply = data["letters"][-1]
    assert reply["reply_to"] == req_id and reply["docs"][0]["id"] == doc_id

    # the shared file is evidence now: stored under yazisma/, indexed, searchable by the assistant
    doc = conn.execute("SELECT path, category FROM documents WHERE id = ?", (doc_id,)).fetchone()
    assert doc["path"].startswith("yazisma/") and doc["category"].startswith("yazisma/")
    assert "3.875,40" in tools.search_documents(conn, "bordro eylül")

    # read status
    assert lawyer.get("/api/yazisma/ozet").json()["unread"] == 1
    lawyer.post("/api/yazisma/okundu", data={"last_id": reply["id"]})
    assert lawyer.get("/api/yazisma/ozet").json()["unread"] == 0

    # re-opening a request
    lawyer.post(f"/api/yazisma/{req_id}/durum", data={"status": "acik"})
    assert client.get("/api/yazisma/ozet").json()["open_requests"] == 1

    # WhatsApp notice opens a chat with the other person and a link back to the site
    url = client.get("/api/yazisma/whatsapp?to=avukat").json()["url"]
    assert url.startswith("https://wa.me/905321112233?text=") and "dava.example" in url
    assert client.get("/api/yazisma/whatsapp?to=nobody").status_code == 404
    assert client.get("/api/yazisma").json()["whatsapp_contacts"] == [{"name": "avukat", "display": "avukat"}]


def test_correspondence_validation(web):
    c = client_for(web, "abdulkadir")
    assert c.post("/api/yazisma", data={"body": ""}).status_code == 422
    assert c.post("/api/yazisma", data={"body": "x", "kind": "spam"}).status_code == 422
    assert c.post("/api/yazisma", data={"body": "x", "reply_to": "999"}).status_code == 404
    assert c.post("/api/yazisma", data={"body": "x"}, files={"files": ("a.exe", b"MZ")}).status_code == 415
    assert TestClient(web.app).get("/api/yazisma").status_code == 401


def test_assistant_can_read_open_requests(conn):
    assert tools.run_tool(conn, "read_correspondence", {})[0] == "Yazışma yok."
    rid = correspondence.add_letter(conn, "avukat", "Kira dekontlarını gönderin", "talep", [], None)
    correspondence.add_letter(conn, "abdulkadir", "Tamam", "mesaj", [], rid)
    out, err = tools.run_tool(conn, "read_correspondence", {"only_open_requests": True})
    assert not err and "TALEP (açık)" in out and "Kira dekontlarını" in out and "Tamam" not in out
    assert "read_correspondence" in [t.get("name") for t in tools.TOOLS]


# ------------------------------------------------------------------ explorer logic (docs.js under Node)

JS = Path(__file__).resolve().parent.parent / "dava" / "static" / "docs.js"


def node(expr: str):
    script = f"const m = require({json.dumps(str(JS))}); process.stdout.write(JSON.stringify({expr}));"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


DOCS = [
    {"id": 1, "title": "Kira Sözleşmesi", "category": "drive/Deliller/Sözlesme", "kind": "pdf", "mtime": 100, "size": 50, "added_at": "2026-10-01"},
    {"id": 2, "title": "IMG 2610", "category": "drive/Deliller/Video/Evin_Pislikleri", "kind": "video", "mtime": 300, "size": 9000, "added_at": "2026-10-03"},
    {"id": 3, "title": "Bordro Ocak", "category": "drive/Deliller/Mali", "kind": "pdf", "mtime": 200, "size": 10, "added_at": "2026-10-02",
     "description": "Ecenur net maaş"},
    {"id": 4, "title": "Delil Rehberi", "category": "rehber", "kind": "text", "mtime": 50, "size": 5, "added_at": "2026-10-04"},
]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_explorer_tree_filter_and_sort():
    tree = node(f"m.buildTree({json.dumps(DOCS)})")
    assert tree["count"] == 4 and [c["path"] for c in tree["children"]] == ["rehber", "drive"]  # fixed root order
    deliller = tree["children"][1]["children"][0]
    assert deliller["count"] == 3 and [c["name"] for c in deliller["children"]] == ["Mali", "Sözlesme", "Video"]
    assert tree["children"][0]["name"] == "Delil rehberi"

    ids = lambda opts: [d["id"] for d in node(f"m.filterSort({json.dumps(DOCS)}, {json.dumps(opts)})")]
    assert ids({"folder": "drive/Deliller", "sort": "date-desc"}) == [2, 3, 1]
    assert ids({"folder": "drive/Deliller", "sub": False}) == []
    assert ids({"folder": "drive", "kind": "pdf", "sort": "size-desc"}) == [1, 3]
    assert ids({"query": "MAAS"}) == [3]          # description search, Turkish-insensitive
    assert ids({"query": "sozlesme"}) == [1]
    assert ids({"sort": "added-desc"}) == [4, 2, 3, 1]
    assert node("m.formatSize(9437184)") == "9.0 MB" and node("m.stepIcon('Mevzuat / içtihat aranıyor')") == "⚖️"
