"""Monitoring page: access log, usage figures, filters, admin-only access."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

from dava import audit, monitoring
from dava.users import hash_password


@pytest.fixture()
def web(conn):
    from dava import web
    web.conn = conn
    for name in ("admin", "avukat"):
        conn.execute("INSERT OR REPLACE INTO users(name, pw_hash) VALUES (?, ?)", (name, hash_password(f"{name}-sifre-123456")))
    conn.commit()
    return web


def client_for(web, name, password=None):
    c = TestClient(web.app)
    c.post("/giris", data={"name": name, "password": password or f"{name}-sifre-123456"}, follow_redirects=False)
    return c


def events(conn):
    return [(r["event"], r["user_name"]) for r in conn.execute("SELECT event, user_name FROM audit ORDER BY id")]


def test_logins_failures_and_logouts_are_logged_with_ip(web, conn):
    client_for(web, "avukat", "yanlis-sifre")
    c = client_for(web, "admin")
    c.post("/cikis", follow_redirects=False)
    assert events(conn) == [("giris_hatali", "avukat"), ("giris", "admin"), ("cikis", "admin")]
    row = conn.execute("SELECT ip, user_agent FROM audit WHERE event = 'giris'").fetchone()
    assert row["ip"] == "testclient" and row["user_agent"]


def test_removed_users_session_is_rejected_and_logged(web, conn):
    c = client_for(web, "avukat")
    conn.execute("DELETE FROM users WHERE name = 'avukat'")
    conn.commit()
    assert c.get("/api/sohbetler").status_code == 401
    assert ("oturum_reddedildi", "avukat") in events(conn)


def test_file_opens_are_logged_once_per_ten_minutes(web, conn):
    c = client_for(web, "avukat")
    doc_id = conn.execute("SELECT id FROM documents WHERE title = 'Kira Sozlesmesi'").fetchone()["id"]
    for _ in range(3):  # a PDF viewer makes several requests for one opening
        assert c.get(f"/dosya/belge/{doc_id}").status_code == 200
    opens = conn.execute("SELECT detail FROM audit WHERE event = 'dosya_acildi'").fetchall()
    assert [r["detail"] for r in opens] == [f"B{doc_id} Kira Sozlesmesi"]


def test_uploads_correspondence_and_deletions_are_logged(web, conn):
    c = client_for(web, "admin")
    c.post("/api/delil", data={"folder": "yuklemeler"}, files={"files": ("not.txt", b"yeni", "text/plain")})
    r = c.post("/api/yazisma", data={"body": "Bordroyu gönderin", "kind": "talep"})
    c.post(f"/api/yazisma/{r.json()['id']}/durum", data={"status": "tamam"})
    conv = c.post("/api/sohbetler").json()["id"]
    c.delete(f"/api/sohbetler/{conv}")
    logged = [e for e, _ in events(conn)]
    assert logged == ["giris", "yukleme", "yazisma", "talep_durumu", "sohbet_silindi"]
    detail = conn.execute("SELECT detail FROM audit WHERE event = 'yukleme'").fetchone()["detail"]
    assert "not.txt" in detail and "yuklemeler" in detail


def test_monitoring_api_is_admin_only(web):
    lawyer = client_for(web, "avukat")
    admin = client_for(web, "admin")
    for path in ["/api/izleme/ozet", "/api/izleme/izler", "/api/izleme/denetim", "/api/izleme/sistem", "/izleme"]:
        assert lawyer.get(path).status_code == 403, path
        assert admin.get(path).status_code == 200, path
        assert TestClient(web.app).get(path, follow_redirects=False).status_code in (401, 307), path


def _trace(conn, user, tier, model, cost, ms, day, status="ok", cache=0, question="soru"):
    tid = conn.execute("""INSERT INTO traces(user_name, question, tier, model, cost_usd, duration_ms, started_at,
                          status, cache_hit) VALUES (?,?,?,?,?,?,?,?,?)""",
                       (user, question, tier, model, cost, ms, f"{day}T10:00:00", status, cache)).lastrowid
    conn.execute("""INSERT INTO spans(trace_id, kind, name, started_at, duration_ms, model, cost_usd)
                    VALUES (?, 'llm', 'x', ?, ?, ?, ?)""", (tid, f"{day}T10:00:00", ms, model, cost))
    conn.commit()


def test_summary_figures(conn):
    today = date(2026, 10, 28)
    _trace(conn, "hilal", "hizli", "gpt-6-luna", 0.001, 2000, "2026-10-28")
    _trace(conn, "hilal", "derin", "gpt-6.1-sol-2026-10-01", 0.20, 30000, "2026-10-28", status="error")
    _trace(conn, "abdulkadir", "dengeli", "gpt-6.1-terra", 0.02, 10000, "2026-10-25")
    _trace(conn, "abdulkadir", "onbellek", None, 0.0001, 500, "2026-10-25", cache=1)
    _trace(conn, "abdulkadir", "derin", "claude-opus-5-5", 0.30, 20000, "2026-10-01")  # old Claude run
    s = monitoring.summary(conn, 30, today=today)
    assert s["today"]["questions"] == 2 and s["today"]["errors"] == 1 and s["today"]["error_rate"] == 0.5
    assert s["week"]["questions"] == 4 and s["week"]["cache_rate"] == 0.25
    assert s["month"]["cost"] == pytest.approx(0.5211)
    assert s["week"]["p50_ms"] == 10000 and s["week"]["p95_ms"] == 30000  # cache hits excluded from latency
    day = {d["day"]: d for d in s["daily"]}
    assert len(s["daily"]) == 30 and day["2026-10-28"]["gpt-6.1-sol"] == pytest.approx(0.20)  # dated model id -> family
    assert day["2026-10-01"]["diğer"] == pytest.approx(0.30)
    assert s["series"] == ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.1-sol", "diğer"]
    assert [u["user"] for u in s["by_user"]] == ["abdulkadir", "hilal"]
    # tiles and chart agree: today's chart column equals today's tile
    assert sum(day["2026-10-28"][k] for k in s["series"]) == pytest.approx(s["today"]["cost"])


def test_chart_day_follows_the_trace_not_the_span_clock(conn):
    """Spans written with a local clock (UTC+1) must not move a late-evening request to the next day."""
    tid = conn.execute("INSERT INTO traces(user_name, question, cost_usd, started_at, status) "
                       "VALUES ('x', 'q', 0.5, '2026-10-27T23:30:00', 'ok')").lastrowid
    conn.execute("INSERT INTO spans(trace_id, kind, name, started_at, duration_ms, model, cost_usd) "
                 "VALUES (?, 'llm', 'x', '2026-10-28T00:30:00', 1, 'gpt-6.1-sol', 0.5)", (tid,))
    conn.commit()
    day = {d["day"]: d for d in monitoring.summary(conn, 30, today=date(2026, 10, 28))["daily"]}
    assert day["2026-10-27"]["gpt-6.1-sol"] == pytest.approx(0.5) and day["2026-10-28"]["gpt-6.1-sol"] == 0


def test_trace_and_access_filters(conn):
    _trace(conn, "hilal", "hizli", "gpt-6-luna", 0.001, 2000, "2026-10-28", question="Kira ne kadar?")
    _trace(conn, "abdulkadir", "onbellek", None, 0, 500, "2026-10-28", cache=1, question="Kira bedeli?")
    _trace(conn, "abdulkadir", "derin", "gpt-6.1-sol", 0.1, 9000, "2026-10-28", status="error", question="Nafaka")
    assert monitoring.traces(conn, user="hilal")["total"] == 1
    assert monitoring.traces(conn, tier="onbellek")["total"] == 1
    assert monitoring.traces(conn, status="error")["items"][0]["question"] == "Nafaka"
    assert monitoring.traces(conn, q="Kira")["total"] == 2
    assert monitoring.traces(conn, limit=1, offset=1)["items"][0]["question"] == "Kira bedeli?"

    audit.log(conn, "giris_hatali", "hilal", "")
    audit.log(conn, "yukleme", "abdulkadir", "B9 bordro.pdf → drive/Deliller")
    log = monitoring.access_log(conn, event="giris_hatali")
    assert log["total"] == 1 and log["items"][0]["event_label"] == "Hatalı giriş denemesi"
    assert monitoring.access_log(conn, q="bordro")["total"] == 1
    assert monitoring.access_log(conn, days=1)["total"] == 2


def test_system_overview(conn):
    s = monitoring.system(conn)
    assert s["counts"]["documents"] > 0 and s["counts"]["messages"] == 8
    assert s["disk"]["total"] > s["disk"]["free"] > 0 and s["db_bytes"] > 0


def test_user_cli_changes_are_logged(conn, monkeypatch):
    import sys

    from dava import users
    monkeypatch.setattr(users.getpass, "getpass", lambda prompt="": "cok-gizli-sifre-123")
    monkeypatch.setattr(sys, "argv", ["users", "add", "yeni"])
    users.main()
    monkeypatch.setattr(sys, "argv", ["users", "remove", "yeni"])
    users.main()
    assert [e for e, u in events(conn) if u == "yeni"] == ["kullanici_eklendi", "kullanici_silindi"]
