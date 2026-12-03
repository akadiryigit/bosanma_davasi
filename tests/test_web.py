import json

import pytest
from fastapi.testclient import TestClient

from dava.users import hash_password

from .fake_api import FakeClient, response, text


@pytest.fixture()
def web(conn):
    from dava import llm, web
    web.conn = conn
    for name in ("admin", "avukat"):
        conn.execute("INSERT OR REPLACE INTO users(name, pw_hash) VALUES (?, ?)", (name, hash_password(f"{name}-sifre-123456")))
    conn.commit()
    llm._client = FakeClient(verdicts=[{"tier": "hizli", "reason": "test"}] * 5,
                               replies=[response([text("Cevap [M:2]")], model="gpt-6-luna")] * 5)
    return TestClient(web.app)


def login(client, name):
    r = client.post("/giris", data={"name": name, "password": f"{name}-sifre-123456"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_everything_requires_login(web):
    for path in ["/api/sohbetler", "/api/belgeler", "/api/mesaj/1", "/dosya/belge/1",
                 "/dosya/medya/00000005-PHOTO-2025-05-11-09-37-12.jpg", "/api/izleme/izler"]:
        assert web.get(path).status_code == 401, path
    assert web.get("/", follow_redirects=False).headers["location"] == "/giris"
    r = web.post("/giris", data={"name": "admin", "password": "yanlis"}, follow_redirects=False)
    assert r.headers["location"] == "/giris?hata=1"


def test_removing_a_user_ends_their_session(web, conn):
    login(web, "avukat")
    assert web.get("/api/sohbetler").status_code == 200
    conn.execute("DELETE FROM users WHERE name = 'avukat'")
    conn.commit()
    assert web.get("/api/sohbetler").status_code == 401


def test_monitoring_is_admin_only(web):
    login(web, "avukat")
    assert web.get("/api/ben").json() == {"user": "avukat", "admin": False, "display": "avukat", "title": ""}
    assert web.get("/api/izleme/izler").status_code == 403
    assert web.get("/izleme").status_code == 403


def test_chat_stream_and_monitoring(web):
    login(web, "admin")
    conv = web.post("/api/sohbetler").json()["id"]
    r = web.post(f"/api/sohbetler/{conv}/mesaj", data={"text": "Kira ne kadar?", "mode": "otomatik"})
    events = [json.loads(line[6:]) for line in r.text.split("\n\n") if line.startswith("data: ")]
    assert [e["t"] for e in events][:1] == ["route"] and events[-1]["t"] == "done"
    assert "".join(e["v"] for e in events if e["t"] == "text") == "Cevap [M:2]"

    history = web.get(f"/api/sohbetler/{conv}").json()
    assert history["title"] == "Kira ne kadar?"
    assert history["messages"][0] == {"role": "user", "text": "Kira ne kadar?", "files": [], "author": "admin"}

    traces = web.get("/api/izleme/izler").json()["items"]
    assert traces[0]["question"] == "Kira ne kadar?" and traces[0]["status"] == "ok"
    detail = web.get(f"/api/izleme/izler/{traces[0]['id']}").json()
    assert [s["kind"] for s in detail["spans"]] == ["cache", "router", "llm"]
    summary = web.get("/api/izleme/ozet").json()
    assert summary["month"]["questions"] >= 1 and summary["today"]["cost"] > 0
    assert web.get("/izleme").status_code == 200


def test_invalid_mode_and_upload_type_rejected(web):
    login(web, "admin")
    conv = web.post("/api/sohbetler").json()["id"]
    assert web.post(f"/api/sohbetler/{conv}/mesaj", data={"text": "x", "mode": "turbo"}).status_code == 422
    r = web.post(f"/api/sohbetler/{conv}/mesaj", data={"text": "x"}, files={"files": ("a.exe", b"MZ")})
    assert r.status_code == 415


def test_evidence_guide_endpoint(web, data_dir):
    assert web.get("/api/rehber").status_code == 401
    login(web, "admin")
    assert web.get("/api/rehber").json()["markdown"] == "Delil rehberi henüz yok."
    guide = data_dir / "rehber" / "Delil_Rehberi.md"
    guide.parent.mkdir(exist_ok=True)
    guide.write_text("# Delil Rehberi\n\n[B:1] kira", encoding="utf-8")
    assert web.get("/api/rehber").json()["markdown"].startswith("# Delil Rehberi")
    guide.unlink()


def test_media_traversal_blocked_over_http(web):
    login(web, "admin")
    assert web.get("/dosya/medya/00000005-PHOTO-2025-05-11-09-37-12.jpg").status_code == 200
    for bad in ["..%2F..%2Fetc%2Fpasswd", "%2Fetc%2Fpasswd", "..%2Fdava.db"]:
        assert web.get(f"/dosya/medya/{bad}").status_code == 404, bad
