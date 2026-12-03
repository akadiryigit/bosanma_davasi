"""End-to-end tests against the real Claude API and the real case data.

    RUN_LIVE=1 uv run pytest tests/test_live.py -v -s

Costs a few dollars per run. Conversations and cache entries created here are
deleted afterwards; their traces stay (user "canli-test") so the runs can be
inspected on /izleme.
"""
import asyncio
import json
import os
import re
import secrets

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("RUN_LIVE") != "1", reason="set RUN_LIVE=1 to call the real API")

USER = "canli-test"
if os.environ.get("RUN_LIVE") == "1":
    os.environ["ADMIN_USERS"] = USER


@pytest.fixture(scope="module")
def app():
    from fastapi.testclient import TestClient

    from dava import web
    from dava.users import hash_password
    password = secrets.token_urlsafe(16)
    web.conn.execute("INSERT OR REPLACE INTO users(name, pw_hash) VALUES (?, ?)", (USER, hash_password(password)))
    web.conn.commit()
    first_trace = web.conn.execute("SELECT coalesce(max(id), 0) FROM traces").fetchone()[0]
    first_cache = web.conn.execute("SELECT coalesce(max(id), 0) FROM semcache").fetchone()[0]
    client = TestClient(web.app)
    client.post("/giris", data={"name": USER, "password": password})
    yield client, web.conn, first_trace
    web.conn.execute("DELETE FROM conversations WHERE user_name = ?", (USER,))
    web.conn.execute("DELETE FROM semcache WHERE id > ?", (first_cache,))
    web.conn.execute("DELETE FROM users WHERE name = ?", (USER,))
    web.conn.commit()


def ask(client, text, conv=None, files=None, **form):
    conv = conv or client.post("/api/sohbetler").json()["id"]
    r = client.post(f"/api/sohbetler/{conv}/mesaj", data={"text": text, **form}, files=files)
    assert r.status_code == 200, r.text
    events = [json.loads(line[6:]) for line in r.text.split("\n\n") if line.startswith("data: ")]
    answer = "".join(e["v"] for e in events if e["t"] == "text")
    errors = [e["v"] for e in events if e["t"] == "error"]
    route = next((e for e in events if e["t"] == "route"), None)
    print(f"\n--- {text}\n    route: {route}\n    tools: {[e['label'] + ' ' + e['detail'] for e in events if e['t'] == 'tool']}"
          f"\n    errors: {errors}\n    answer: {answer[:700]}")
    return conv, events, answer, errors


def last_trace(conn):
    t = conn.execute("SELECT * FROM traces WHERE user_name = ? ORDER BY id DESC LIMIT 1", (USER,)).fetchone()
    spans = conn.execute("SELECT kind, name, model, cost_usd, error, meta FROM spans WHERE trace_id = ? ORDER BY id", (t["id"],)).fetchall()
    print(f"    trace #{t['id']}: {t['status']} tier={t['tier']} model={t['model']} {t['duration_ms']} ms ${t['cost_usd']:.4f}"
          f" spans={[s['kind'] + ':' + s['name'] for s in spans]}")
    return t, spans


def test_every_tier_accepts_the_request_shape():
    """Same tools (incl. web search), reasoning settings and store=False on all three models."""
    from dava.agent import ALL_TOOLS, CACHE_KEY
    from dava.llm import get_client
    from dava.router import TIERS

    async def probe(tier):
        async with get_client().responses.stream(
            model=tier.model, instructions="Kısa cevap ver.", tools=ALL_TOOLS,
            input=[{"role": "user", "content": [{"type": "input_text", "text": "Sadece 'merhaba' yaz."}]}],
            reasoning={"effort": tier.effort, "summary": "auto"}, include=["reasoning.encrypted_content"],
            store=False, max_output_tokens=2000, prompt_cache_key=CACHE_KEY,
        ) as stream:
            return await stream.get_final_response()

    for tier in TIERS.values():
        r = asyncio.run(probe(tier))
        print(tier.name, r.model, r.status, r.output_text)
        assert r.status == "completed" and r.model.startswith(tier.model)


def test_router_sends_simple_questions_cheap_and_hard_ones_deep():
    from dava import router
    from dava.llm import get_client

    async def classify(question):
        return await router.route(get_client(), question, has_files=False)

    simple = asyncio.run(classify("Ortak konutun aylık kirası ne kadar?"))
    hard = asyncio.run(classify("Karşı tarafın ikinci cevap dilekçesindeki kusur iddialarını delillerle "
                                "karşılaştır ve hangi noktalara itiraz etmemiz gerektiğini değerlendir."))
    print("simple:", simple.tier.name, simple.reason, "| hard:", hard.tier.name, hard.reason)
    assert simple.tier.name == "hizli"
    assert hard.tier.name == "derin"


def test_simple_question_end_to_end(app):
    client, conn, _ = app
    _, _events, answer, errors = ask(client, "Ortak konutun aylık kirası ne kadar?")
    trace, spans = last_trace(conn)
    assert not errors and trace["status"] == "ok"
    assert "1.470" in answer or "1470" in answer
    # [B:6 s.2] and (B:6 s.2) both become clickable chips in the UI (tests/test_citations.py)
    assert re.search(r"[\[(](B|M):\d+", answer), "answer must cite its source as [B:n]/(B:n) or [M:n]"
    assert trace["tier"] == "hizli" and trace["cost_usd"] > 0
    assert any(s["kind"] == "tool" for s in spans), "facts must come from the evidence tools"


def test_semantic_cache_hits_paraphrase_and_rejects_different_question(app):
    client, conn, _ = app
    # Note: "kira bedeli" is deliberately avoided - it can mean the 1.280 € Kaltmiete
    # rather than the 1.470 € total, and the judge rightly refuses to treat it as the same.
    _, events, answer, errors = ask(client, "Ortak evin kirası aylık ne kadar?")
    assert not errors and "1.470" in answer
    t, spans = last_trace(conn)
    print("    cache span:", next((s["meta"] for s in spans if s["kind"] == "cache"), None))
    assert events[0]["t"] == "cache", "paraphrase of the previous question should be served from cache"
    assert t["cache_hit"] == 1 and t["cost_usd"] < 0.01

    _, events, answer, _errors = ask(client, "Otopark için aylık ne kadar ödeniyor?")
    assert events[0]["t"] == "route", "a different question must not be answered from cache"
    assert "20" in answer


def test_whatsapp_question_with_context(app):
    client, conn, _ = app
    _, _events, answer, errors = ask(client, "31.08.2026 akşamki sesli aramadan sonra Ecenur ne yazdı? Mesajları tarihleriyle göster.")
    _trace, spans = last_trace(conn)
    assert not errors and "[M:" in answer
    tools_used = {s["name"] for s in spans if s["kind"] == "tool"}
    assert tools_used & {"search_messages", "read_messages"}


def test_model_switch_inside_one_conversation(app):
    """Luna -> Sol -> Terra in one thread: replayed reasoning and tool items must be accepted by each model."""
    client, conn, first_trace = app
    conv, _, _, errors1 = ask(client, "Düğün tarihi neydi?", mode="hizli")
    _, _, _answer2, errors2 = ask(client, "Bu tarihten sonraki ilk ay içinde taraflar arasında ev düzeni konusunda ne konuşulmuş? Kısaca değerlendir.",
                                 conv=conv, mode="derin")
    _, _, answer3, errors3 = ask(client, "Bunu üç maddede özetle.", conv=conv, mode="dengeli")
    assert not (errors1 or errors2 or errors3)
    assert answer3.strip()
    models = [r["model"] for r in conn.execute(
        "SELECT s.model FROM spans s JOIN traces t ON t.id = s.trace_id "
        "WHERE t.conv_id = ? AND t.id > ? AND s.kind = 'llm' AND s.model IS NOT NULL", (conv, first_trace))]
    print("    models used:", models)
    assert {m.split("-2")[0] for m in models} >= {"gpt-6-luna", "gpt-6.1-sol", "gpt-6.1-terra"}


def test_pdf_upload_goes_deep_and_is_saved_as_evidence(app):
    from dava import config
    client, conn, _ = app
    pdf = config.DATA_DIR / "drive" / "Deliller" / "Sözlesme" / "Yigit-Abdulkadir-Kira-Sözlesmesi.pdf"
    before = conn.execute("SELECT count(*) FROM documents").fetchone()[0]
    with pdf.open("rb") as f:
        _, _events, answer, errors = ask(client, "Bu sözleşmede kiracı kim, kira bedeli ne ve sözleşme hangi tarihte başlıyor?",
                                        files={"files": ("kira.pdf", f.read(), "application/pdf")})
    trace, _ = last_trace(conn)
    assert not errors and trace["tier"] == "derin"
    assert "Abdulkadir" in answer
    # identical to an existing document, so no duplicate evidence was created
    assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == before


def test_legal_question_cites_articles_from_official_sources(app):
    client, conn, _ = app
    _, _events, answer, errors = ask(client, "Karşı tarafın 2.500.000 TL manevi tazminat talebinin yasal dayanağı nedir ve "
                                            "hangi şartlarla kabul edilebilir? Kısaca değerlendir.", mode="derin")
    _trace, spans = last_trace(conn)
    searches = sum(json.loads(s["meta"] or "{}").get("web_searches", 0) for s in spans if s["kind"] == "llm")
    print(f"    web searches: {searches}")
    assert not errors
    assert re.search(r"TMK\s*m\.?\s*174", answer), "must cite the article (TMK m.174)"
    assert searches >= 1, "must check the statute/case law with web search"
    from dava.agent import WEB_SEARCH
    official = "|".join(re.escape(d) for d in WEB_SEARCH["filters"]["allowed_domains"])
    assert re.search(rf"https?://([\w-]+\.)*({official})", answer), "must link an official source"


def test_monitoring_shows_the_runs(app):
    client, _conn, first_trace = app
    traces = [t for t in client.get("/api/izleme/izler?limit=50").json()["items"] if t["id"] > first_trace]
    assert traces and all(t["status"] == "ok" for t in traces), [(t["id"], t["error"]) for t in traces if t["status"] != "ok"]
    total = sum(t["cost_usd"] for t in traces)
    print(f"\n    {len(traces)} traces, estimated total ${total:.3f}")
