"""OpenAI client and the small helpers shared by the router, cache judge and analysis."""
import asyncio
import json
import weakref

import openai

from . import config

_client = None  # tests put a fake client here
_per_loop: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, openai.AsyncOpenAI]" = weakref.WeakKeyDictionary()


def get_client() -> openai.AsyncOpenAI:
    """One client per event loop: its connection pool belongs to the loop that created it."""
    if _client is not None:
        return _client
    loop = asyncio.get_running_loop()
    client = _per_loop.get(loop)
    if client is None:
        client = _per_loop[loop] = openai.AsyncOpenAI(api_key=config.OPENAI_API_KEY or None)
    return client


def clean_item(item: dict) -> dict:
    """Output item ready to send back as input: the SDK's stream helper adds
    parsed fields the API rejects."""
    return {k: v for k, v in item.items() if k not in ("parsed_arguments", "parsed")}


async def json_call(client, *, model: str, instructions: str, text: str, name: str, schema: dict):
    """One structured-output call; returns (data | None, usage | None, note)."""
    try:
        response = await client.responses.create(
            model=model,
            instructions=instructions,
            input=text,
            reasoning={"effort": "low"},
            text={"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
            max_output_tokens=2000,
            store=False,
        )
    except openai.APIError as e:
        return None, None, f"hata: {type(e).__name__}"
    if response.status != "completed":
        return None, response.usage, f"tamamlanmadı ({response.status})"
    try:
        return json.loads(response.output_text), response.usage, ""
    except json.JSONDecodeError:
        return None, response.usage, "geçersiz JSON"


def is_out_of_credit(e: Exception) -> bool:
    body = getattr(e, "body", None)
    code = body.get("code") if isinstance(body, dict) else None
    return code == "insufficient_quota" or "insufficient_quota" in str(e) or "billing" in str(e).lower()
