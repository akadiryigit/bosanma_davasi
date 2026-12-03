"""Estimated USD cost per request from the API's usage report.

Rates are USD per million tokens (OpenAI list prices as published October 2026;
gpt-6.1-sol from OpenAI's announcement, the others from price comparisons).
Cache writes are not priced separately in those sources, so they are counted
at the normal input rate. Flex processing is half price. These are estimates
for the monitoring page; the OpenAI dashboard is authoritative.
"""

# model: (input, cached input, output)
RATES = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.1-terra": (1.00, 0.05, 5.00),
    "gpt-6.1-sol": (2.00, 0.10, 10.00),
    "gpt-6-astra": (10.00, 1.00, 50.00),
}
LONG_PROMPT = 272_000            # above this, input costs 2x and output 1.5x
WEB_SEARCH_PER_CALL = 10.00 / 1000


def _get(obj, name, default=0):
    value = obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)
    return default if value is None else value


def usage_numbers(usage, web_searches: int = 0) -> dict:
    """Flatten an OpenAI usage object (or its dict form) into plain counts.

    OpenAI's input_tokens already includes cached and cache-write tokens;
    "input" here is only the uncached, non-written remainder.
    """
    details = _get(usage, "input_tokens_details", None)
    cached = _get(details, "cached_tokens") if details else 0
    written = _get(details, "cache_write_tokens") if details else 0
    total_in = _get(usage, "input_tokens")
    return {
        "input": max(total_in - cached - written, 0),
        "cache_read": cached,
        "cache_write": written,
        "output": _get(usage, "output_tokens"),
        "web_searches": web_searches,
        "prompt_total": total_in,
    }


def cost_usd(model: str, n: dict, flex: bool = False) -> float:
    # Longest prefix first, so "gpt-6.1-sol-2026-…" matches gpt-6.1-sol
    base = next((k for k in sorted(RATES, key=len, reverse=True) if model.startswith(k)), None)
    if base is None:
        return 0.0
    rate_in, rate_cached, rate_out = RATES[base]
    if n.get("prompt_total", 0) > LONG_PROMPT:
        rate_in, rate_cached, rate_out = rate_in * 2, rate_cached * 2, rate_out * 1.5
    tokens = (n["input"] + n["cache_write"]) * rate_in + n["cache_read"] * rate_cached + n["output"] * rate_out
    cost = tokens / 1e6 * (0.5 if flex else 1.0)
    return cost + n["web_searches"] * WEB_SEARCH_PER_CALL
