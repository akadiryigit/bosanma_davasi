"""Agent loop: cache check, model routing, then the tool-using answer (OpenAI Responses API).

Every step is recorded as a span on a trace (see trace.py), so the /izleme
page shows exactly what happened for each question and what it cost.

Conversations are stored as Responses API input items and replayed in full
(store=False: OpenAI keeps no copy). Reasoning items are kept in their
encrypted form so the model sees its earlier reasoning on later steps.
"""
import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from importlib.resources import files

import openai

from . import config, router, semcache
from .llm import clean_item, get_client, is_out_of_credit
from .tools import LABELS, TOOLS, run_tool
from .trace import Trace

MAX_STEPS = 25
MAX_TRANSIENT_RETRIES = 2
MAX_OUTPUT_TOKENS = 32000
CACHE_KEY = "dava-asistani"  # same instructions for everyone, so share the prompt cache

# Official Turkish legal sources for statutes and case law
WEB_SEARCH = {
    "type": "web_search",
    "filters": {"allowed_domains": [
        "mevzuat.gov.tr", "resmigazete.gov.tr", "anayasa.gov.tr", "yargitay.gov.tr",
        "danistay.gov.tr", "adalet.gov.tr", "barobirlik.org.tr", "istanbulbarosu.org.tr",
    ]},
    "search_context_size": "low",
    "user_location": {"type": "approximate", "country": "TR"},
}
ALL_TOOLS = [*TOOLS, WEB_SEARCH]


def folder_overview(conn: sqlite3.Connection) -> str:
    """A few lines per folder instead of the full 800+ item catalog (cheaper on every call)."""
    rows = conn.execute("""SELECT category, count(*) AS n, min(id) AS a, max(id) AS b,
                                  group_concat(DISTINCT kind) AS kinds
                           FROM documents GROUP BY category ORDER BY category""").fetchall()
    lines = [f"- {r['category']}: {r['n']} dosya ({r['kinds']}), B:{r['a']}–B:{r['b']}" for r in rows]
    return "\n".join(lines) + "\n\nBelgelerin adlarını görmek için list_documents (category ile), içerik için search_documents kullan."


def instructions(conn: sqlite3.Connection) -> str:
    """Stable instructions: prompt, case summary, folder overview. Nothing time-dependent,
    so the prompt cache keeps working until the summary or the folders change."""
    prompt = files("dava").joinpath("prompt.md").read_text(encoding="utf-8")
    summary = config.CASE_SUMMARY_PATH.read_text(encoding="utf-8") if config.CASE_SUMMARY_PATH.exists() else "(özet yok)"
    return (f"{prompt}\n\n# Dava özeti (Abdulkadir'in hazırladığı çalışma notu)\n\n{summary}"
            f"\n\n# Delil klasörleri\n\n{folder_overview(conn)}")


def load_history(conn: sqlite3.Connection, conv_id: int) -> list[dict]:
    """All stored input items of a conversation, in order."""
    rows = conn.execute("SELECT content_json FROM turns WHERE conv_id = ? ORDER BY id", (conv_id,)).fetchall()
    return [item for r in rows for item in json.loads(r["content_json"])]


def load_turns(conn: sqlite3.Connection, conv_id: int) -> list[tuple[str, list]]:
    rows = conn.execute("SELECT role, content_json FROM turns WHERE conv_id = ? ORDER BY id", (conv_id,)).fetchall()
    return [(r["role"], json.loads(r["content_json"])) for r in rows]


def save_turn(conn: sqlite3.Connection, conv_id: int, role: str, items: list) -> None:
    conn.execute("INSERT INTO turns(conv_id, role, content_json) VALUES (?,?,?)",
                 (conv_id, role, json.dumps(items, ensure_ascii=False)))
    conn.execute("UPDATE conversations SET updated_at = datetime('now') WHERE id = ?", (conv_id,))
    conn.commit()


def assistant_text(items: list[dict]) -> str:
    return "".join(part.get("text", "") for item in items if item.get("type") == "message"
                   for part in item.get("content", []) if part.get("type") == "output_text")


def _last_answer(conn, conv_id) -> str:
    for role, items in reversed(load_turns(conn, conv_id)):
        if role == "assistant" and (text := assistant_text(items)):
            return text
    return ""


def _transient(e: Exception) -> bool:
    """Server-side hiccups worth one more try: 5xx and dropped connections."""
    if isinstance(e, openai.APIConnectionError):
        return True
    return isinstance(e, openai.APIStatusError) and e.status_code >= 500


def _tool_detail(args: dict) -> str:
    for key in ("query", "file", "doc_id", "around_id", "category"):
        if key in args:
            return str(args[key])
    if "date_from" in args or "date_to" in args:
        return f"{args.get('date_from', '…')} – {args.get('date_to', '…')}"
    return ""


async def answer(conn: sqlite3.Connection, conv_id: int, user_content: list, *, user: str,
                 question: str, has_files: bool, mode: str = "otomatik", fresh: bool = False) -> AsyncIterator[dict]:
    """Answer one user message, yielding UI events; always closes its trace.

    user_content is the list of input_text / input_image / input_file parts.
    """
    trace = Trace(conn, conv_id=conv_id, user=user, question=question)
    status, error = "ok", None
    try:
        async for event in _answer(conn, trace, conv_id, user_content, question=question,
                                   has_files=has_files, mode=mode, fresh=fresh):
            if event["t"] == "error":
                status, error = "error", event["v"]
            yield event
    except GeneratorExit:  # browser closed the connection mid-answer
        status, error = "error", "Bağlantı kesildi"
        raise
    except Exception as e:
        status, error = "error", f"{type(e).__name__}: {e}"
        raise
    finally:
        trace.finish(status, error)


async def _answer(conn, trace: Trace, conv_id, user_content, *, question, has_files, mode, fresh):
    client = get_client()
    first_turn = not conn.execute("SELECT 1 FROM turns WHERE conv_id = ? LIMIT 1", (conv_id,)).fetchone()
    cacheable = first_turn and not has_files and bool(question.strip()) and mode == "otomatik"
    version = semcache.evidence_version(conn)
    user_item = {"role": "user", "content": user_content}

    # 1. Semantic cache: only for stand-alone first questions without files
    if cacheable and not fresh:
        with trace.span("cache", "semantic_lookup", input=question) as span:
            hit = await semcache.lookup(conn, client, question, version, span)
            span.output = {"hit": bool(hit), "matched": hit["question"] if hit else None}
        if hit:
            save_turn(conn, conv_id, "user", [user_item])
            save_turn(conn, conv_id, "assistant", [{
                "type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": hit["answer"], "annotations": []}],
            }])
            trace.update(cache_hit=1, tier="onbellek", route_reason=f"Önbellek #{hit['id']}")
            yield {"t": "cache", "question": hit["question"], "created_at": hit["created_at"]}
            yield {"t": "text", "v": hit["answer"]}
            yield {"t": "done"}
            return

    # 2. Route to a model tier
    with trace.span("router", "route", input={"question": question, "has_files": has_files, "mode": mode}) as span:
        route = await router.route(client, question, has_files=has_files,
                                   previous_answer=_last_answer(conn, conv_id), mode=mode)
        if route.usage is not None:
            span.set_usage(router.ROUTER_MODEL, route.usage)
        span.output = {"tier": route.tier.name, "model": route.tier.model, "effort": route.tier.effort, "reason": route.reason}
    tier = route.tier
    trace.update(tier=tier.name, model=tier.model, route_reason=route.reason)
    yield {"t": "route", "tier": tier.label, "model": tier.model, "reason": route.reason}

    # 3. Tool-using answer
    save_turn(conn, conv_id, "user", [user_item])
    history = load_history(conn, conv_id)
    system = instructions(conn)
    answer_text = []
    transient_retries = 0

    for step in range(MAX_STEPS):
        streamed = 0  # characters of text sent to the browser during this attempt
        with trace.span("llm", f"{tier.model} adım {step + 1}",
                        input={"effort": tier.effort, "items": len(history), "last": history[-1]}) as span:
            try:
                async with client.responses.stream(
                    model=tier.model,
                    instructions=system,
                    input=history,
                    tools=ALL_TOOLS,
                    reasoning={"effort": tier.effort, "summary": "auto"},
                    include=["reasoning.encrypted_content"],
                    store=False,
                    max_output_tokens=MAX_OUTPUT_TOKENS,
                    prompt_cache_key=CACHE_KEY,
                ) as stream:
                    async for event in stream:
                        if event.type == "response.output_text.delta":
                            streamed += len(event.delta)
                            yield {"t": "text", "v": event.delta}
                        elif event.type == "response.reasoning_summary_text.delta":
                            yield {"t": "thinking", "v": event.delta}
                        elif event.type == "response.output_item.added" and event.item.type == "web_search_call":
                            yield {"t": "tool", "label": "Mevzuat / içtihat aranıyor", "detail": ""}
                    response = await stream.get_final_response()
            except (openai.APIStatusError, openai.APIConnectionError) as e:
                span.error = f"{getattr(e, 'status_code', 'bağlantı')}: {getattr(e, 'message', e)}"
                if is_out_of_credit(e):
                    yield {"t": "error", "v": "OpenAI API kredisi bitti. platform.openai.com → Billing üzerinden kredi "
                                              "yüklendikten sonra soruyu tekrar sorun."}
                    return
                if isinstance(e, openai.RateLimitError):
                    yield {"t": "error", "v": "API kullanım sınırına ulaşıldı. Bir dakika sonra tekrar deneyin."}
                    return
                # Errors that interrupt a stream; nothing from this attempt was saved, so re-run it
                if _transient(e) and transient_retries < MAX_TRANSIENT_RETRIES:
                    transient_retries += 1
                    span.meta["retry"] = transient_retries
                    yield {"t": "retry", "drop": streamed}
                    await asyncio.sleep(2 * transient_retries)
                    continue
                if isinstance(e, openai.APIConnectionError):
                    yield {"t": "error", "v": "OpenAI API'ye bağlanılamadı. İnternet bağlantısını kontrol edin."}
                else:
                    yield {"t": "error", "v": f"OpenAI API hatası ({e.status_code}): {e.message}"}
                return

            items = [clean_item(o.to_dict()) for o in response.output]
            searches = sum(1 for o in response.output if o.type == "web_search_call")
            span.set_usage(response.model, response.usage, searches)
            span.output = items
            span.meta.update({"status": response.status, "served_by": response.model})
            if response.incomplete_details:
                span.meta["incomplete"] = response.incomplete_details.reason

        if response.status == "failed":
            yield {"t": "error", "v": f"Model cevap üretemedi: {response.error.message if response.error else 'bilinmeyen hata'}"}
            return
        save_turn(conn, conv_id, "assistant", items)
        history += items
        answer_text.append(response.output_text)

        refused = any(p.get("type") == "refusal" for o in items if o.get("type") == "message" for p in o.get("content", []))
        if refused:
            yield {"t": "error", "v": "Model bu isteği yanıtlamayı reddetti. Soruyu farklı biçimde sormayı deneyin."}
            return
        if response.status == "incomplete":
            reason = response.incomplete_details.reason if response.incomplete_details else ""
            msg = ("Cevap uzunluk sınırına takıldı. Soruyu daraltarak tekrar deneyin." if reason == "max_output_tokens"
                   else f"Cevap tamamlanamadı ({reason}).")
            yield {"t": "error", "v": msg}
            return

        calls = [o for o in response.output if o.type == "function_call"]
        if not calls:
            if cacheable:
                await semcache.store(conn, question, "".join(answer_text), response.model, version)
            yield {"t": "done"}
            return

        outputs = []
        for call in calls:
            try:
                args = json.loads(call.arguments or "{}")
            except json.JSONDecodeError:
                args = None
            yield {"t": "tool", "label": LABELS.get(call.name, call.name), "detail": _tool_detail(args or {})}
            with trace.span("tool", call.name, input=args if args is not None else call.arguments) as span:
                content, is_error = run_tool(conn, call.name, args) if args is not None else ("Geçersiz JSON argüman.", True)
                span.output = content
                if is_error:
                    span.error = content if isinstance(content, str) else "araç hatası"
                    content = f"HATA: {content}"
            outputs.append({"type": "function_call_output", "call_id": call.call_id, "output": content})
        save_turn(conn, conv_id, "tool", outputs)
        history += outputs

    yield {"t": "error", "v": "Çok fazla adım gerekti; soruyu daha küçük parçalara bölmeyi deneyin."}
