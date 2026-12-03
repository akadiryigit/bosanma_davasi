"""Remove everything the browser test (tests/ui_smoke.cjs) created: user, messages, chats, uploaded files.

    uv run python tests/ui_cleanup.py
"""
import json
import shutil

from dava import config
from dava.db import connect

USER = "ui-test"

conn = connect()
letters = conn.execute("SELECT id, doc_ids FROM letters WHERE author = ?", (USER,)).fetchall()
doc_ids = [d for r in letters for d in json.loads(r["doc_ids"])]
doc_ids += [r["id"] for r in conn.execute("SELECT id FROM documents WHERE note LIKE ?", (f"%{USER}%",))]
removed_files = 0
for doc_id in set(doc_ids):
    row = conn.execute("SELECT path FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        continue
    (config.DATA_DIR / row["path"]).unlink(missing_ok=True)
    (config.PREVIEW_DIR / f"{doc_id}.mp4").unlink(missing_ok=True)
    for (pid,) in conn.execute("SELECT id FROM doc_pages WHERE doc_id = ?", (doc_id,)).fetchall():
        conn.execute("DELETE FROM doc_fts WHERE rowid = ?", (pid,))
    conn.execute("DELETE FROM doc_pages WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    removed_files += 1
shutil.rmtree(config.DATA_DIR / "yuklemeler" / "ui-test", ignore_errors=True)
for folder in sorted(config.CORRESPONDENCE_DIR.glob("*"), reverse=True) if config.CORRESPONDENCE_DIR.exists() else []:
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
conn.execute("DELETE FROM letters WHERE author = ?", (USER,))
conn.execute("DELETE FROM letters_seen WHERE user_name = ?", (USER,))
conn.execute("DELETE FROM conversations WHERE user_name = ?", (USER,))
conn.execute("DELETE FROM semcache WHERE question LIKE 'Kira sözleşmesinde depozito%'")
conn.execute("DELETE FROM users WHERE name = ?", (USER,))
conn.commit()
print(f"ui-test cleanup: {len(letters)} letters, {removed_files} files removed")
