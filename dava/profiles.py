"""User profiles: display name, title, WhatsApp number, e-mail - managed by each user themselves.

The login name (users.name) stays the technical key everywhere; the display
name is what people see ("Avukat Hilal" instead of "hilal").
"""
import re
import sqlite3

from . import config
from .users import hash_password, verify

PHONE = re.compile(r"^\+[1-9]\d{7,14}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
FIELDS = ("display_name", "title", "phone", "email")
MIN_PASSWORD = 12


def get(conn: sqlite3.Connection, name: str) -> dict | None:
    row = conn.execute("SELECT name, display_name, title, phone, email, created_at, updated_at FROM users WHERE name = ?",
                       (name,)).fetchone()
    if not row:
        return None
    return dict(row) | {"display": row["display_name"] or row["name"], "admin": name in config.ADMIN_USERS}


def display_names(conn: sqlite3.Connection) -> dict[str, str]:
    """login name -> what to show; unknown names (deleted users, 'sistem') show as they are."""
    return {r["name"]: r["display_name"] or r["name"] for r in conn.execute("SELECT name, display_name FROM users")}


def display(conn: sqlite3.Connection, name: str) -> str:
    return display_names(conn).get(name, name)


def clean(fields: dict) -> tuple[dict, dict]:
    """Normalise and validate profile input; returns (values, errors by field)."""
    values, errors = {}, {}
    name = " ".join((fields.get("display_name") or "").split())
    if len(name) > 60:
        errors["display_name"] = "En fazla 60 karakter."
    values["display_name"] = name
    title = " ".join((fields.get("title") or "").split())
    if len(title) > 40:
        errors["title"] = "En fazla 40 karakter."
    values["title"] = title
    phone = re.sub(r"[\s\-()]", "", fields.get("phone") or "")
    if phone.startswith("00"):
        phone = "+" + phone[2:]
    if phone and not PHONE.match(phone):
        errors["phone"] = "Uluslararası biçimde yazın: + ve ülke kodu ile, ör. +905321234567."
    values["phone"] = phone
    email = (fields.get("email") or "").strip()
    if email and (len(email) > 120 or not EMAIL.match(email)):
        errors["email"] = "Geçerli bir e-posta adresi yazın."
    values["email"] = email
    return values, errors


def update(conn: sqlite3.Connection, name: str, fields: dict) -> tuple[dict | None, dict]:
    values, errors = clean(fields)
    if errors:
        return None, errors
    conn.execute(f"UPDATE users SET {', '.join(f'{k} = ?' for k in FIELDS)}, updated_at = datetime('now') WHERE name = ?",
                 (*[values[k] for k in FIELDS], name))
    conn.commit()
    return get(conn, name), {}


def change_password(conn: sqlite3.Connection, name: str, current: str, new: str, repeat: str) -> str | None:
    """Returns an error message, or None when the password was changed."""
    if not verify(conn, name, current):
        return "Mevcut şifre yanlış."
    if len(new) < MIN_PASSWORD:
        return f"Yeni şifre en az {MIN_PASSWORD} karakter olmalı."
    if new != repeat:
        return "Yeni şifreler aynı değil."
    if new == current:
        return "Yeni şifre eskisinden farklı olmalı."
    conn.execute("UPDATE users SET pw_hash = ?, updated_at = datetime('now') WHERE name = ?", (hash_password(new), name))
    conn.commit()
    return None


def whatsapp_number(conn: sqlite3.Connection, name: str) -> str:
    """The profile number; the old .env setting is only a fallback."""
    row = conn.execute("SELECT phone FROM users WHERE name = ?", (name,)).fetchone()
    return (row["phone"] if row and row["phone"] else config.WHATSAPP_NUMBERS.get(name, "")).strip()


def whatsapp_contacts(conn: sqlite3.Connection, me: str) -> list[dict]:
    """Everyone else who can be notified on WhatsApp."""
    names = display_names(conn)
    out = []
    for name in sorted(set(names) | set(config.WHATSAPP_NUMBERS)):
        if name != me and name in names and whatsapp_number(conn, name):
            out.append({"name": name, "display": names[name]})
    return out


def my_data(conn: sqlite3.Connection, name: str, limit: int = 50) -> dict:
    """What the system stores about this user (transparency for the user themselves)."""
    from .audit import EVENTS
    activity = conn.execute("SELECT ts, event, detail, ip, user_agent FROM audit WHERE user_name = ? ORDER BY id DESC LIMIT ?",
                            (name, limit)).fetchall()
    counts = {
        "conversations": conn.execute("SELECT count(*) FROM conversations WHERE user_name = ?", (name,)).fetchone()[0],
        "questions": conn.execute("SELECT count(*) FROM traces WHERE user_name = ? AND kind = 'chat'", (name,)).fetchone()[0],
        "letters": conn.execute("SELECT count(*) FROM letters WHERE author = ?", (name,)).fetchone()[0],
    }
    return {"profile": get(conn, name), "counts": counts,
            "activity": [dict(r) | {"event_label": EVENTS.get(r["event"], r["event"])} for r in activity]}
