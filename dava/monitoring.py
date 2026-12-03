"""Figures for the admin monitoring page (/izleme): usage and cost, traces, access log, system state."""
import shutil
import sqlite3
from datetime import date, timedelta

from . import audit, config, profiles

# Model families shown as separate series (fixed order = fixed colour slot in the chart)
MODEL_SERIES = [config.MODEL_FAST, config.MODEL_BALANCED, config.MODEL_DEEP]
OTHER = "diğer"


def model_family(model: str | None) -> str:
    if not model:
        return OTHER
    return next((m for m in sorted(MODEL_SERIES, key=len, reverse=True) if model.startswith(m)), OTHER)


def _percentile(values: list[int], p: float) -> int | None:
    if not values:
        return None
    values = sorted(values)
    k = max(0, min(len(values) - 1, round(p / 100 * (len(values) - 1))))
    return values[k]


def _period(conn, since: str) -> dict:
    rows = conn.execute("""SELECT cost_usd, cache_hit, status, duration_ms FROM traces
                           WHERE kind = 'chat' AND started_at >= ?""", (since,)).fetchall()
    durations = [r["duration_ms"] for r in rows if r["duration_ms"] is not None and not r["cache_hit"]]
    n = len(rows)
    analysis = conn.execute("SELECT coalesce(sum(cost_usd), 0) FROM traces WHERE kind = 'analyze' AND started_at >= ?",
                            (since,)).fetchone()[0]
    return {
        "questions": n,
        "cost": sum(r["cost_usd"] for r in rows) + analysis,
        "analysis_cost": analysis,
        "cache_hits": sum(r["cache_hit"] for r in rows),
        "errors": sum(r["status"] == "error" for r in rows),
        "cache_rate": (sum(r["cache_hit"] for r in rows) / n) if n else None,
        "error_rate": (sum(r["status"] == "error" for r in rows) / n) if n else None,
        "p50_ms": _percentile(durations, 50),
        "p95_ms": _percentile(durations, 95),
    }


def summary(conn: sqlite3.Connection, days: int = 30, today: date | None = None) -> dict:
    today = today or date.today()
    start = today - timedelta(days=days - 1)
    month_start = today.replace(day=1)

    # daily cost per model family, from spans (each model call carries its own cost)
    daily = {(start + timedelta(d)).isoformat(): dict.fromkeys([*MODEL_SERIES, OTHER], 0.0) for d in range(days)}
    # the day comes from the trace, so the chart and the tiles always agree on dates
    for r in conn.execute("""SELECT substr(t.started_at, 1, 10) AS day, s.model, sum(s.cost_usd) AS cost
                             FROM spans s JOIN traces t ON t.id = s.trace_id
                             WHERE s.model IS NOT NULL AND t.started_at >= ? GROUP BY day, s.model""", (start.isoformat(),)):
        if r["day"] in daily:
            daily[r["day"]][model_family(r["model"])] += r["cost"]
    series = [s for s in [*MODEL_SERIES, OTHER] if any(v[s] for v in daily.values())] or MODEL_SERIES

    by_user = conn.execute("""SELECT coalesce(user_name, '-') AS user, count(*) AS questions, sum(cost_usd) AS cost,
                                     sum(status = 'error') AS errors, max(started_at) AS last
                              FROM traces WHERE kind = 'chat' AND started_at >= ?
                              GROUP BY user ORDER BY cost DESC""", (start.isoformat(),)).fetchall()
    by_tier = conn.execute("""SELECT coalesce(tier, '-') AS tier, count(*) AS n, sum(cost_usd) AS cost FROM traces
                              WHERE kind = 'chat' AND started_at >= ? GROUP BY tier ORDER BY n DESC""",
                           (start.isoformat(),)).fetchall()
    security = conn.execute("""SELECT sum(event = 'giris') AS logins, sum(event = 'giris_hatali') AS failed,
                                      count(DISTINCT CASE WHEN event = 'giris' THEN ip END) AS ips
                               FROM audit WHERE ts >= strftime('%Y-%m-%dT%H:%M:%S', 'now', '-1 day')""").fetchone()
    return {
        "days": days,
        "today": _period(conn, today.isoformat()),
        "week": _period(conn, (today - timedelta(days=6)).isoformat()),
        "month": _period(conn, month_start.isoformat()),
        "series": series,
        "daily": [{"day": d, **{s: round(v[s], 6) for s in series}} for d, v in daily.items()],
        "by_user": [dict(r) for r in by_user],
        "by_tier": [dict(r) for r in by_tier],
        "security_24h": {"logins": security["logins"] or 0, "failed": security["failed"] or 0, "ips": security["ips"] or 0},
    }


def traces(conn, *, limit=50, offset=0, user=None, tier=None, status=None, q=None, days=None) -> dict:
    where, args = ["1"], []
    if user:
        where.append("user_name = ?"); args.append(user)
    if tier:
        where.append("(CASE WHEN cache_hit THEN 'onbellek' ELSE tier END) = ?"); args.append(tier)
    if status:
        where.append("status = ?"); args.append(status)
    if q:
        where.append("(question LIKE ? OR error LIKE ?)"); args += [f"%{q}%", f"%{q}%"]
    if days:
        where.append("started_at >= date('now', ?)"); args.append(f"-{int(days) - 1} day")
    sql = " AND ".join(where)
    total = conn.execute(f"SELECT count(*) FROM traces WHERE {sql}", args).fetchone()[0]
    rows = conn.execute(f"""SELECT id, conv_id, user_name, question, kind, tier, model, route_reason, cache_hit,
                                   status, error, started_at, duration_ms, input_tokens, output_tokens,
                                   cache_read_tokens, cache_write_tokens, cost_usd
                            FROM traces WHERE {sql} ORDER BY id DESC LIMIT ? OFFSET ?""",
                        [*args, max(1, min(int(limit), 200)), max(0, int(offset))]).fetchall()
    users = [r[0] for r in conn.execute("SELECT DISTINCT user_name FROM traces WHERE user_name IS NOT NULL ORDER BY 1")]
    return {"items": [dict(r) for r in rows], "total": total, "users": users}


def access_log(conn, *, limit=100, offset=0, user=None, event=None, q=None, days=None) -> dict:
    where, args = ["1"], []
    if user:
        where.append("user_name = ?"); args.append(user)
    if event:
        where.append("event = ?"); args.append(event)
    if q:
        where.append("(detail LIKE ? OR ip LIKE ? OR user_agent LIKE ?)"); args += [f"%{q}%"] * 3
    if days:
        where.append("ts >= strftime('%Y-%m-%dT%H:%M:%S', 'now', ?)"); args.append(f"-{int(days)} days")
    sql = " AND ".join(where)
    total = conn.execute(f"SELECT count(*) FROM audit WHERE {sql}", args).fetchone()[0]
    rows = conn.execute(f"SELECT * FROM audit WHERE {sql} ORDER BY id DESC LIMIT ? OFFSET ?",
                        [*args, max(1, min(int(limit), 500)), max(0, int(offset))]).fetchall()
    items = [dict(r) | {"event_label": audit.EVENTS.get(r["event"], r["event"])} for r in rows]
    users = [r[0] for r in conn.execute("SELECT DISTINCT user_name FROM audit WHERE user_name IS NOT NULL ORDER BY 1")]
    return {"items": items, "total": total, "events": audit.EVENTS, "users": users}


def system(conn) -> dict:
    disk = shutil.disk_usage(config.DATA_DIR)
    db_bytes = sum(p.stat().st_size for p in config.DATA_DIR.glob("dava.db*") if p.is_file())
    users = conn.execute("""SELECT u.name, u.display_name, u.title, u.phone != '' AS has_phone, u.created_at,
                                   (SELECT max(ts) FROM audit a WHERE a.user_name = u.name AND a.event = 'giris') AS last_login,
                                   (SELECT count(*) FROM traces t WHERE t.user_name = u.name) AS questions
                            FROM users u ORDER BY u.name""").fetchall()
    count = lambda sql: conn.execute(sql).fetchone()[0]
    return {
        "disk": {"total": disk.total, "used": disk.used, "free": disk.free},
        "db_bytes": db_bytes,
        "counts": {
            "documents": count("SELECT count(*) FROM documents"),
            "messages": count("SELECT count(*) FROM messages"),
            "conversations": count("SELECT count(*) FROM conversations"),
            "letters": count("SELECT count(*) FROM letters"),
            "cache_entries": count("SELECT count(*) FROM semcache"),
            "traces": count("SELECT count(*) FROM traces"),
        },
        "users": [dict(r) | {"admin": r["name"] in config.ADMIN_USERS} for r in users],
        "models": {"hizli": config.MODEL_FAST, "dengeli": config.MODEL_BALANCED, "derin": config.MODEL_DEEP},
        "domain": config.PUBLIC_URL,
        "whatsapp_contacts": [c["name"] for c in profiles.whatsapp_contacts(conn, "")],
    }
