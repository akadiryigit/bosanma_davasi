import asyncio

from dava import analyze, llm

from .fake_api import FakeClient, response, text, tool


def test_report_runs_tools_saves_and_indexes(conn, data_dir):
    client = FakeClient(replies=[response([tool("list_documents", {})]),
                                 response([text("## Yeni Deliller\n\nKira 1.470 € [B:1].")])])
    llm._client = client
    asyncio.run(analyze.report("Test Raporu", "Delilleri incele."))
    first = client.stream_calls[0]["input"][0]
    assert first["role"] == "user" and first["content"][0]["type"] == "input_text"
    reports = list((data_dir / "analizler").glob("*_Test_Raporu.md"))
    assert len(reports) == 1 and "Kira 1.470 €" in reports[0].read_text(encoding="utf-8")
    doc = conn.execute("SELECT note FROM documents WHERE path LIKE 'analizler/%'").fetchone()
    assert doc["note"] == "Yapay zekâ analizi"


def test_report_resume_continues_the_same_conversation(conn):
    llm._client = FakeClient(replies=[response([text("İlk kısım")]), response([text("Tamamı")])])
    asyncio.run(analyze.report("Devam Testi", "Delilleri incele."))
    conv_id = conn.execute("SELECT id FROM conversations WHERE title = 'Devam Testi'").fetchone()["id"]
    asyncio.run(analyze.report("", "", resume=conv_id))
    users = conn.execute("SELECT count(*) FROM turns WHERE conv_id = ? AND role = 'user'", (conv_id,)).fetchone()[0]
    assert users == 2


def test_describe_uses_flex_and_falls_back(conn, data_dir, monkeypatch):
    import httpx
    import openai

    calls = []

    class Responses:
        async def create(self, **kw):
            calls.append(kw.get("service_tier"))
            if kw.get("service_tier") == "flex":
                resp = httpx.Response(400, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
                raise openai.BadRequestError("Invalid service_tier for this model", response=resp, body={})
            return response([text("Kırmızı bir kare.")], model="gpt-6-luna")

    client = FakeClient()
    client.responses = Responses()
    llm._client = client
    monkeypatch.setattr(analyze, "_flex_available", True)
    asyncio.run(analyze.describe("Album", 2))
    assert calls[:2] == ["flex", None]  # first call learns flex is unavailable, the rest skip it
    described = conn.execute("SELECT count(*) FROM documents WHERE description = 'Kırmızı bir kare.'").fetchone()[0]
    assert described == 2
