import asyncio
import json

import httpx
import openai
import pytest

from dava import agent, llm, router, semcache
from dava.pricing import cost_usd, usage_numbers

from .fake_api import Boom, FakeClient, refusal, response, text, tool


def run(gen):
    async def collect():
        return [e async for e in gen]
    return asyncio.run(collect())


def new_conv(conn):
    cid = conn.execute("INSERT INTO conversations(user_name, title) VALUES ('admin', 't')").lastrowid
    conn.commit()
    return cid


def ask(conn, client, question, conv_id=None, **kw):
    llm._client = client
    conv_id = conv_id or new_conv(conn)
    content = [{"type": "input_text", "text": f"[Yazan: admin]\n{question}"}]
    return conv_id, run(agent.answer(conn, conv_id, content, user="admin", question=question,
                                     has_files=kw.pop("has_files", False), **kw))


def _error(cls, status, body):
    resp = httpx.Response(status, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    return cls(body.get("message", "err"), response=resp, body=body)


# ------------------------------------------------------------------ pricing

def test_cost_estimates():
    sol = usage_numbers({"input_tokens": 100_000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 0})
    assert cost_usd("gpt-6.1-sol", sol) == pytest.approx(0.2)
    # cached tokens are part of input_tokens and billed at the cached rate
    cached = usage_numbers({"input_tokens": 100_000, "input_tokens_details": {"cached_tokens": 100_000}, "output_tokens": 0})
    assert cached["input"] == 0 and cost_usd("gpt-6.1-sol", cached) == pytest.approx(0.01)
    assert cost_usd("gpt-6-luna", usage_numbers({"input_tokens": 0, "output_tokens": 1_000_000})) == pytest.approx(0.5)
    assert cost_usd("gpt-6.1-terra-2026-10-26", usage_numbers({"output_tokens": 1_000_000})) == pytest.approx(5.0)
    assert cost_usd("gpt-6.1-sol", usage_numbers({}, web_searches=3)) == pytest.approx(0.03)
    assert cost_usd("gpt-6-luna", usage_numbers({"input_tokens": 200_000}), flex=True) == pytest.approx(0.01)
    long = usage_numbers({"input_tokens": 300_000, "input_tokens_details": {"cached_tokens": 0}})
    assert cost_usd("gpt-6.1-sol", long) == pytest.approx(0.3 * 2 * 2)  # >272K prompt: input at 2x
    assert cost_usd("unknown-model", sol) == 0.0
    assert sol["prompt_total"] == 100_000


# ------------------------------------------------------------------ router

def test_router_hard_rules_skip_the_classifier():
    client = FakeClient()
    assert asyncio.run(router.route(client, "x", has_files=True)).tier.name == "derin"
    assert asyncio.run(router.route(client, "a" * 2000, has_files=False)).tier.name == "derin"
    r = asyncio.run(router.route(client, "x", has_files=True, mode="hizli"))
    assert r.tier.name == "hizli" and r.reason == "Kullanıcı seçimi"
    assert client.create_calls == []


def test_router_classifies_and_fails_safe():
    client = FakeClient(verdicts=[{"tier": "hizli", "reason": "tek olgu"}])
    r = asyncio.run(router.route(client, "Kira ne kadar?", has_files=False))
    assert (r.tier.model, r.reason) == ("gpt-6-luna", "tek olgu")
    call = client.create_calls[0]
    assert call["model"] == "gpt-6-luna" and call["text"]["format"]["type"] == "json_schema"
    assert call["store"] is False

    err = openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
    r = asyncio.run(router.route(FakeClient(verdicts=[err]), "Kira?", has_files=False))
    assert r.tier.name == "derin" and "güvenli" in r.reason


# ------------------------------------------------------------------ agent loop + tracing

def test_agent_runs_tools_and_traces_everything(conn):
    client = FakeClient(
        verdicts=[{"tier": "dengeli", "reason": "liste"}],
        replies=[
            response([tool("search_messages", {"query": "kardeş"}), tool("view_media", {"file": "../../etc/passwd"}, id="call_2")],
                     model="gpt-6.1-terra"),
            response([text("Kardeş taksitleri [M:5] mesajında geçiyor.")], model="gpt-6.1-terra"),
        ],
    )
    conv_id, events = ask(conn, client, "Kardeşin okul taksitleri hakkında ne var?")
    kinds = [e["t"] for e in events]
    assert kinds[0] == "route" and kinds[-1] == "done" and kinds.count("tool") == 2
    assert events[0]["model"] == "gpt-6.1-terra"

    # request shape: same tools every time, nothing stored at OpenAI, reasoning kept encrypted
    call = client.stream_calls[0]
    assert call["model"] == "gpt-6.1-terra" and call["reasoning"] == {"effort": "medium", "summary": "auto"}
    assert [t.get("name", t["type"]) for t in call["tools"]] == [t.get("name", t["type"]) for t in agent.ALL_TOOLS]
    assert call["store"] is False and call["include"] == ["reasoning.encrypted_content"]
    assert "Delil klasörleri" in call["instructions"] and "foto_3" not in call["instructions"]  # compact overview only

    # second request replays the calls (without SDK-only fields) and both outputs
    replay = client.stream_calls[1]["input"]
    calls = [i for i in replay if i.get("type") == "function_call"]
    assert len(calls) == 2 and all("parsed_arguments" not in c for c in calls)
    outputs = [i for i in replay if i.get("type") == "function_call_output"]
    assert [o["call_id"] for o in outputs] == ["call_1", "call_2"]
    assert "Kardeşimin" in outputs[0]["output"] and "bulunamadı" in outputs[1]["output"]  # traversal refused

    trace = conn.execute("SELECT * FROM traces ORDER BY id DESC LIMIT 1").fetchone()
    assert (trace["status"], trace["tier"], trace["model"], trace["cache_hit"]) == ("ok", "dengeli", "gpt-6.1-terra", 0)
    spans = conn.execute("SELECT * FROM spans WHERE trace_id = ? ORDER BY id", (trace["id"],)).fetchall()
    assert [s["kind"] for s in spans] == ["cache", "router", "llm", "tool", "tool", "llm"]
    assert json.loads(spans[3]["input"]) == {"query": "kardeş"} and "Kardeşimin" in spans[3]["output"]
    assert spans[2]["input_tokens"] == 1000 and spans[2]["cache_read_tokens"] == 5000 and spans[2]["cost_usd"] > 0
    assert trace["cost_usd"] == pytest.approx(sum(s["cost_usd"] for s in spans))

    # stored conversation: user, assistant (calls), tool outputs, assistant (answer)
    assert [r for r, _ in agent.load_turns(conn, conv_id)] == ["user", "assistant", "tool", "assistant"]


def test_invalid_tool_arguments_are_reported_back_as_errors(conn):
    client = FakeClient(verdicts=[{"tier": "hizli", "reason": "x"}],
                        replies=[response([tool("search_messages", {"q": "yanlış ad"})]), response([text("tamam")])])
    ask(conn, client, "test")
    out = next(i for i in client.stream_calls[1]["input"] if i.get("type") == "function_call_output")["output"]
    assert out.startswith("HATA:") and "query" in out


def test_images_and_pdfs_from_tools_go_back_as_input_items(conn):
    client = FakeClient(verdicts=[{"tier": "hizli", "reason": "x"}],
                        replies=[response([tool("view_media", {"file": "00000005-PHOTO-2025-05-11-09-37-12.jpg"})]),
                                 response([text("Kapı fotoğrafı [F:00000005-PHOTO-2025-05-11-09-37-12.jpg]")])])
    ask(conn, client, "Giriş kapısı fotoğrafı neyi gösteriyor?")
    out = next(i for i in client.stream_calls[1]["input"] if i.get("type") == "function_call_output")["output"]
    assert out[0]["type"] == "input_image" and out[0]["image_url"].startswith("data:image/jpeg;base64,")
    # the trace keeps a size note instead of the image data
    span = conn.execute("SELECT output FROM spans WHERE kind='tool' ORDER BY id DESC").fetchone()["output"]
    assert "base64" not in span and "bayt image/jpeg" in span


def test_mid_stream_server_error_is_retried(conn, monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(agent.asyncio, "sleep", no_sleep)
    err = _error(openai.InternalServerError, 500, {"message": "server error"})
    client = FakeClient(verdicts=[{"tier": "derin", "reason": "x"}],
                        replies=[Boom("Yarım cev", err), response([text("Tam cevap [M:2]")])])
    conv_id, events = ask(conn, client, "soru")
    assert [e["t"] for e in events] == ["route", "text", "retry", "text", "done"]
    assert events[2]["drop"] == len("Yarım cev")
    trace = conn.execute("SELECT * FROM traces ORDER BY id DESC").fetchone()
    assert trace["status"] == "ok"
    llm_spans = conn.execute("SELECT error, meta FROM spans WHERE trace_id = ? AND kind = 'llm' ORDER BY id", (trace["id"],)).fetchall()
    assert "500" in llm_spans[0]["error"] and json.loads(llm_spans[0]["meta"])["retry"] == 1
    assert [r for r, _ in agent.load_turns(conn, conv_id)] == ["user", "assistant"]  # failed attempt left nothing


def test_persistent_server_error_gives_up(conn, monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(agent.asyncio, "sleep", no_sleep)
    err = _error(openai.InternalServerError, 500, {"message": "server error"})
    client = FakeClient(verdicts=[{"tier": "derin", "reason": "x"}], replies=[Boom("a", err) for _ in range(3)])
    _, events = ask(conn, client, "soru")
    assert [e["t"] for e in events].count("retry") == 2 and events[-1]["t"] == "error"


def test_exhausted_credit_gets_a_clear_turkish_message(conn):
    err = _error(openai.RateLimitError, 429, {"message": "You exceeded your current quota", "code": "insufficient_quota"})
    client = FakeClient(verdicts=[{"tier": "derin", "reason": "x"}], replies=[Boom("", err)])
    _, events = ask(conn, client, "soru")
    assert events[-1]["t"] == "error" and "kredisi bitti" in events[-1]["v"]
    assert "retry" not in [e["t"] for e in events]


def test_refusal_incomplete_and_failure_end_trace_as_error(conn):
    for reply, expected in [(response([refusal()]), "reddetti"),
                            (response([text("yarım")], status="incomplete", incomplete="max_output_tokens"), "uzunluk"),
                            (response([], status="failed"), "üretemedi")]:
        client = FakeClient(verdicts=[{"tier": "derin", "reason": "x"}], replies=[reply])
        _, events = ask(conn, client, f"soru {expected}")
        assert events[-1]["t"] == "error" and expected in events[-1]["v"]
        assert conn.execute("SELECT status FROM traces ORDER BY id DESC").fetchone()[0] == "error"


def test_semantic_cache_reuse_and_guards(conn, monkeypatch):
    monkeypatch.setattr(semcache, "embed", lambda q: _fake_vec(q))
    client = FakeClient(verdicts=[{"tier": "hizli", "reason": "x"}],
                        replies=[response([text("Ocak 2026 net maaş 140.688,01 TL [B:2 s.1]")], model="gpt-6-luna")])
    ask(conn, client, "Ecenur Ocak 2026 maaşı ne kadar?")
    assert conn.execute("SELECT count(*) FROM semcache").fetchone()[0] == 1

    # paraphrase + judge says same -> served from cache, no model call
    client = FakeClient(verdicts=[{"same": True, "reason": "aynı"}])
    conv_id, events = ask(conn, client, "Ecenur'un Ocak 2026 maaşı nedir?")
    assert events[0]["t"] == "cache" and "140.688,01" in events[1]["v"] and client.stream_calls == []
    assert tuple(conn.execute("SELECT cache_hit, tier FROM traces ORDER BY id DESC").fetchone()) == (1, "onbellek")
    # the cached answer is stored in the same item format, so the conversation can continue
    assert agent.assistant_text(agent.load_turns(conn, conv_id)[1][1]).startswith("Ocak 2026")

    # different month: the key-term guard rejects it before any judge call
    client = FakeClient(verdicts=[{"tier": "hizli", "reason": "x"}], replies=[response([text("Şubat bilgisi yok.")])])
    _, events = ask(conn, client, "Ecenur Şubat 2026 maaşı ne kadar?")
    assert events[0]["t"] == "route" and len(client.create_calls) == 1

    # judge says different -> fresh answer
    client = FakeClient(verdicts=[{"same": False, "reason": "kapsam farklı"}, {"tier": "hizli", "reason": "x"}],
                        replies=[response([text("Liste...")])])
    _, events = ask(conn, client, "Ecenur Ocak 2026 maaşı ve kesintileri ne kadar?")
    assert events[0]["t"] == "route"

    # "Yeniden yanıtla" bypasses the cache and replaces the stored answer
    client = FakeClient(verdicts=[{"tier": "hizli", "reason": "x"}], replies=[response([text("Yeni cevap")])])
    _, events = ask(conn, client, "Ecenur'un Ocak 2026 maaşı nedir?", fresh=True)
    assert events[0]["t"] == "route"
    assert conn.execute("SELECT count(*) FROM semcache WHERE question = ?", ("Ecenur'un Ocak 2026 maaşı nedir?",)).fetchone()[0] == 1

    # follow-up questions never use the cache
    conv_id, _ = ask(conn, FakeClient(verdicts=[{"tier": "hizli", "reason": "x"}], replies=[response([text("a")])]), "Merhaba")
    client = FakeClient(verdicts=[{"tier": "hizli", "reason": "x"}], replies=[response([text("b")])])
    _, events = ask(conn, client, "Ecenur'un Ocak 2026 maaşı nedir?", conv_id=conv_id)
    assert events[0]["t"] == "route"


def test_cache_expires_when_evidence_changes(conn, data_dir):
    from dava import ingest
    v1 = semcache.evidence_version(conn)
    (data_dir / "drive" / "Deliller" / "Mali" / "Yeni.txt").write_text("yeni delil", encoding="utf-8")
    ingest.import_documents(conn)
    assert semcache.evidence_version(conn) != v1


def test_key_terms():
    assert semcache.key_terms("Ecenur Ocak 2026 maaşı") == (frozenset({"2026"}), frozenset({"ocak"}), frozenset({"ecenur"}))
    assert semcache.key_terms("Ecenur'un Şubat maaşı")[1] == frozenset({"subat"})


def test_trace_preview_hides_binary_and_encrypted_reasoning():
    from dava.trace import _preview
    out = _preview([{"type": "reasoning", "encrypted_content": "x" * 9000, "summary": [{"text": "özet"}]},
                    {"type": "input_file", "file_data": "data:application/pdf;base64," + "A" * 9000}])
    assert "<şifreli akıl yürütme>" in out and "bayt application/pdf" in out and "özet" in out and len(out) < 400


def _fake_vec(q):
    import numpy as np
    v = np.ones(8, dtype=np.float32)  # every question "similar": the guards must do the work
    return v / np.linalg.norm(v)
