"""Manage the people who may log in.

    python -m dava.users add avukat      # prompts for a password
    python -m dava.users list
    python -m dava.users remove avukat
    python -m dava.users profile hilal --display "Avukat Hilal" --title Avukat
                                         # initial profile; users edit it themselves afterwards.
                                         # An empty phone is filled from the old WHATSAPP_NUMBERS setting.
"""
import argparse
import getpass
import hashlib
import hmac
import secrets
import sqlite3

from . import audit, config
from .db import connect

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify(conn: sqlite3.Connection, name: str, password: str) -> bool:
    row = conn.execute("SELECT pw_hash FROM users WHERE name = ?", (name,)).fetchone()
    if not row:
        hash_password(password)  # same work either way, so timing doesn't reveal valid names
        return False
    _, salt, digest = row["pw_hash"].split("$")
    check = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=_N, r=_R, p=_P)
    return hmac.compare_digest(check.hex(), digest)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("add").add_argument("name")
    sub.add_parser("remove").add_argument("name")
    sub.add_parser("list")
    prof = sub.add_parser("profile")
    prof.add_argument("name")
    prof.add_argument("--display")
    prof.add_argument("--title")
    args = ap.parse_args()
    conn = connect()

    if args.cmd == "add":
        password = getpass.getpass(f"{args.name} için şifre (en az 12 karakter): ")
        if len(password) < 12:
            raise SystemExit("Şifre en az 12 karakter olmalı.")
        if password != getpass.getpass("Tekrar: "):
            raise SystemExit("Şifreler aynı değil.")
        # an upsert, not INSERT OR REPLACE: resetting a password must keep the profile
        conn.execute("INSERT INTO users(name, pw_hash) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET pw_hash = excluded.pw_hash",
                     (args.name, hash_password(password)))
        conn.commit()
        audit.log(conn, "kullanici_eklendi", args.name, "komut satırı (sunucu)")
        print(f"Kullanıcı kaydedildi: {args.name}")
    elif args.cmd == "remove":
        conn.execute("DELETE FROM users WHERE name = ?", (args.name,))
        conn.commit()
        audit.log(conn, "kullanici_silindi", args.name, "komut satırı (sunucu)")
        print(f"Silindi: {args.name}")
    elif args.cmd == "profile":
        from . import profiles
        current = profiles.get(conn, args.name)
        if not current:
            raise SystemExit(f"Böyle bir kullanıcı yok: {args.name}")
        fields = {k: current[k] for k in profiles.FIELDS}
        if args.display is not None:
            fields["display_name"] = args.display
        if args.title is not None:
            fields["title"] = args.title
        fields["phone"] = fields["phone"] or config.WHATSAPP_NUMBERS.get(args.name, "")
        updated, errors = profiles.update(conn, args.name, fields)
        if errors:
            raise SystemExit("; ".join(f"{k}: {v}" for k, v in errors.items()))
        audit.log(conn, "profil_guncellendi", args.name, "komut satırı (sunucu)")
        print(f"{args.name}: {updated['display']}" + (f" · {updated['title']}" if updated["title"] else "")
              + (" · WhatsApp numarası kayıtlı" if updated["phone"] else " · WhatsApp numarası yok"))
    else:
        for row in conn.execute("SELECT name, display_name, title, phone != '' AS phone, created_at FROM users ORDER BY name"):
            print(f"{row['name']}\t{row['display_name'] or '-'}\t{row['title'] or '-'}\t"
                  f"{'WhatsApp var' if row['phone'] else 'WhatsApp yok'}\t{row['created_at']}")


if __name__ == "__main__":
    main()
