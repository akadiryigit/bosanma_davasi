"""Own profile: display name ("Avukat Hilal"), WhatsApp number, password change, own data."""
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from dava import config, correspondence, profiles
from dava.users import hash_password, verify


@pytest.fixture()
def web(conn, monkeypatch):
    from dava import web
    web.conn = conn
    for name in ("abdulkadir", "hilal"):
        conn.execute("INSERT OR REPLACE INTO users(name, pw_hash) VALUES (?, ?)", (name, hash_password(f"{name}-sifre-123456")))
    conn.commit()
    monkeypatch.setattr(config, "WHATSAPP_NUMBERS", {})
    monkeypatch.setattr(config, "PUBLIC_URL", "https://dava.example")
    return web


def client_for(web, name, password=None):
    c = TestClient(web.app)
    r = c.post("/giris", data={"name": name, "password": password or f"{name}-sifre-123456"}, follow_redirects=False)
    assert r.headers["location"] == "/", name
    return c


def events(conn, user):
    return [(r["event"], r["detail"]) for r in conn.execute("SELECT event, detail FROM audit WHERE user_name = ? ORDER BY id", (user,))]


def test_profile_update_and_display_names_everywhere(web, conn):
    lawyer, client = client_for(web, "hilal"), client_for(web, "abdulkadir")
    assert lawyer.get("/api/ben").json()["display"] == "hilal"  # no profile yet: login name

    r = lawyer.post("/api/profil", data={"display_name": "  Avukat   Hilal ", "title": "Avukat",
                                         "phone": "+90 (553) 111-22 33", "email": "hilal@example.com"})
    assert r.status_code == 200
    p = r.json()
    assert p["display_name"] == "Avukat Hilal" and p["phone"] == "+905531112233"
    assert lawyer.get("/api/ben").json() == {"user": "hilal", "admin": False, "display": "Avukat Hilal", "title": "Avukat"}
    # the audit log records which fields changed, never the values
    assert events(conn, "hilal")[-1] == ("profil_guncellendi", "display_name, title, phone, email")
    lawyer.post("/api/profil", data={"display_name": "Avukat Hilal", "title": "Avukat", "phone": "+905531112233",
                                     "email": "hilal@example.com"})
    assert [e for e, _ in events(conn, "hilal")].count("profil_guncellendi") == 1  # unchanged save: not logged again

    # correspondence shows the display name, the login name stays the key
    lawyer.post("/api/yazisma", data={"body": "Bordroyu gönderin", "kind": "talep"})
    letter = client.get("/api/yazisma").json()["letters"][-1]
    assert letter["author"] == "hilal" and letter["author_display"] == "Avukat Hilal"
    assert "Avukat Hilal — TALEP" in correspondence.read_correspondence(conn)

    # conversation list and chat bubbles; an old turn written with the login name is shown with the new name
    conv = lawyer.post("/api/sohbetler").json()["id"]
    conn.execute("INSERT INTO turns(conv_id, role, content_json) VALUES (?, 'user', ?)",
                 (conv, '[{"role": "user", "content": [{"type": "input_text", "text": "[Yazan: hilal]\\nMerhaba"}]}]'))
    conn.commit()
    assert next(c for c in client.get("/api/sohbetler").json() if c["id"] == conv)["user_display"] == "Avukat Hilal"
    assert client.get(f"/api/sohbetler/{conv}").json()["messages"][0]["author"] == "Avukat Hilal"


def test_whatsapp_number_comes_from_the_profile(web):
    lawyer, client = client_for(web, "hilal"), client_for(web, "abdulkadir")
    assert client.get("/api/yazisma").json()["whatsapp_contacts"] == []
    assert client.get("/api/yazisma/whatsapp?to=hilal").status_code == 404

    lawyer.post("/api/profil", data={"display_name": "Avukat Hilal", "phone": "00905531112233"})
    client.post("/api/profil", data={"display_name": "Abdulkadir Yiğit"})
    assert client.get("/api/yazisma").json()["whatsapp_contacts"] == [{"name": "hilal", "display": "Avukat Hilal"}]
    assert lawyer.get("/api/yazisma").json()["whatsapp_contacts"] == []  # the client has no number yet
    url = client.get("/api/yazisma/whatsapp?to=hilal").json()["url"]
    assert url.startswith("https://wa.me/905531112233?text=")
    assert "(Abdulkadir Yiğit)" in unquote(url) and "dava.example/#yazisma" in unquote(url)

    # removing the number removes the button
    lawyer.post("/api/profil", data={"display_name": "Avukat Hilal", "phone": ""})
    assert client.get("/api/yazisma").json()["whatsapp_contacts"] == []


def test_old_env_numbers_still_work_as_fallback(web, conn, monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_NUMBERS", {"hilal": "+905547270000", "eski": "+905550000000"})
    assert profiles.whatsapp_contacts(conn, "abdulkadir") == [{"name": "hilal", "display": "hilal"}]  # removed users skipped
    conn.execute("UPDATE users SET phone = '+905531112233' WHERE name = 'hilal'")
    assert profiles.whatsapp_number(conn, "hilal") == "+905531112233"  # the profile wins


@pytest.mark.parametrize("field, value", [
    ("phone", "05531112233"),            # no country code
    ("phone", "+90 553 abc"),
    ("phone", "+1234"),
    ("email", "not-an-email"),
    ("display_name", "x" * 61),
    ("title", "y" * 41),
])
def test_profile_validation(web, conn, field, value):
    c = client_for(web, "hilal")
    r = c.post("/api/profil", data={field: value})
    assert r.status_code == 422 and field in r.json()["detail"]["errors"]
    assert profiles.get(conn, "hilal")[field] == ""  # nothing saved


def test_password_change(web, conn):
    c = client_for(web, "hilal")
    new = "yeni-uzun-sifre-2026"
    for current, pw, repeat, msg in [
        ("yanlis", new, new, "Mevcut şifre yanlış."),
        ("hilal-sifre-123456", "kisa", "kisa", "en az 12"),
        ("hilal-sifre-123456", new, new + "x", "aynı değil"),
        ("hilal-sifre-123456", "hilal-sifre-123456", "hilal-sifre-123456", "farklı"),
    ]:
        r = c.post("/api/profil/sifre", data={"current": current, "new": pw, "repeat": repeat})
        assert r.status_code == 422 and msg in r.json()["detail"]
    assert verify(conn, "hilal", "hilal-sifre-123456")

    assert c.post("/api/profil/sifre", data={"current": "hilal-sifre-123456", "new": new, "repeat": new}).json() == {"ok": True}
    assert verify(conn, "hilal", new) and not verify(conn, "hilal", "hilal-sifre-123456")
    client_for(web, "hilal", new)  # logs in with the new password
    logged = [e for e, _ in events(conn, "hilal")]
    assert logged.count("sifre_hatali") == 4 and logged.count("sifre_degisti") == 1
    # neither password ever reaches the log
    details = " ".join(d for _, d in events(conn, "hilal"))
    assert new not in details and "hilal-sifre-123456" not in details


def test_my_data_shows_only_my_own_records(web, conn):
    lawyer, client = client_for(web, "hilal"), client_for(web, "abdulkadir")
    lawyer.post("/api/yazisma", data={"body": "Merhaba"})
    lawyer.post("/api/sohbetler")
    data = lawyer.get("/api/profil/verilerim").json()
    assert data["profile"]["name"] == "hilal" and "pw_hash" not in data["profile"]
    assert data["counts"] == {"conversations": 1, "questions": 0, "letters": 1}
    assert {a["event"] for a in data["activity"]} == {"giris", "yazisma"}
    assert data["activity"][0]["event_label"] == "Yazışma mesajı" and data["activity"][0]["ip"] == "testclient"
    assert client.get("/api/profil/verilerim").json()["counts"]["letters"] == 0


def test_profile_needs_login_and_columns_migrate(conn):
    from dava import web
    web.conn = conn
    anon = TestClient(web.app)
    assert anon.get("/api/profil").status_code == 401
    assert anon.post("/api/profil", data={"display_name": "x"}).status_code == 401
    assert anon.post("/api/profil/sifre", data={"current": "a", "new": "b", "repeat": "b"}).status_code == 401

def test_old_database_gets_profile_columns_and_keeps_users():
    import sqlite3

    from dava import db
    old = sqlite3.connect(":memory:")
    old.row_factory = sqlite3.Row
    old.execute("CREATE TABLE users (name TEXT PRIMARY KEY, pw_hash TEXT NOT NULL, created_at TEXT)")
    old.execute("INSERT INTO users(name, pw_hash) VALUES ('hilal', 'h')")
    db._migrate(old)
    db._migrate(old)  # idempotent
    row = old.execute("SELECT * FROM users").fetchone()
    assert row["name"] == "hilal" and row["pw_hash"] == "h" and row["display_name"] == "" and row["phone"] == ""


def test_cli_sets_initial_profile_and_password_reset_keeps_it(conn, monkeypatch):
    import sys

    from dava import users
    monkeypatch.setattr(config, "WHATSAPP_NUMBERS", {"hilal": "+905547270000"})
    conn.execute("INSERT INTO users(name, pw_hash) VALUES ('hilal', ?)", (hash_password("eski-sifre-123456"),))
    conn.commit()
    monkeypatch.setattr(sys, "argv", ["users", "profile", "hilal", "--display", "Avukat Hilal", "--title", "Avukat"])
    users.main()
    p = profiles.get(conn, "hilal")
    assert (p["display"], p["title"], p["phone"]) == ("Avukat Hilal", "Avukat", "+905547270000")  # number carried over

    monkeypatch.setattr(users.getpass, "getpass", lambda prompt="": "yeni-sifre-1234567")
    monkeypatch.setattr(sys, "argv", ["users", "add", "hilal"])
    users.main()
    assert verify(conn, "hilal", "yeni-sifre-1234567")
    assert profiles.get(conn, "hilal")["display_name"] == "Avukat Hilal"  # not wiped by the reset

    monkeypatch.setattr(sys, "argv", ["users", "profile", "yok"])
    with pytest.raises(SystemExit):
        users.main()
