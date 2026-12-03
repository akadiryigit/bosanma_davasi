"""Test setup: an isolated DATA_DIR with a small synthetic case.

Unit tests never touch veri/ or the real API. Live tests (tests/test_live.py)
run only with RUN_LIVE=1 and use the real data and API key.
"""
import os
import shutil
import tempfile
from pathlib import Path

LIVE = os.environ.get("RUN_LIVE") == "1"

if not LIVE:
    TMP = Path(tempfile.mkdtemp(prefix="dava-test-"))
    os.environ["DATA_DIR"] = str(TMP)
    os.environ["SESSION_SECRET"] = "t" * 40
    os.environ["ADMIN_USERS"] = "admin"
    # Share the downloaded embedding model instead of fetching it per run
    real_models = Path(__file__).resolve().parent.parent / "veri" / "modeller"
    if real_models.exists():
        (TMP / "modeller").symlink_to(real_models)

import pytest

CHAT = """‎[15.04.22, 18:37:05] Ecenur Öztürk: ‎Messages and calls are end-to-end encrypted. Only people in this chat can read, listen to, or share them.
[15.04.22, 18:37:19] Abdulkadir Yigit: Merhaba, toplantı uzadı
[10.04.25, 09:00:00] Ecenur Öztürk: İş yine benim tercihim, bekleyebilirdim
[10.04.25, 09:01:00] Abdulkadir Yiğit: Kardeşimin okul taksitleri var
ikinci satır burada
‎[11.05.25, 09:38:06] Ecenur Öztürk: Giriş kapısı ‎<attached: 00000005-PHOTO-2025-05-11-09-37-12.jpg>
‎[11.05.25, 10:00:00] Abdulkadir Yigit: ‎Voice call. ‎12 min
‎[11.05.25, 10:05:00] Ecenur Öztürk: ‎This message was deleted.
[31.08.26, 19:40:00] Ecenur Öztürk: Hakkımı helal etmiyorum
"""


@pytest.fixture(scope="session")
def data_dir():
    from dava import config
    return config.DATA_DIR


@pytest.fixture()
def conn(data_dir):
    """Fresh database with the synthetic chat and a few documents."""
    if LIVE:  # this fixture deletes the database: never against real data
        pytest.skip("unit tests do not run with RUN_LIVE=1")
    from PIL import Image

    from dava import db, ingest
    for name in ("dava.db", "dava.db-wal", "dava.db-shm"):
        (data_dir / name).unlink(missing_ok=True)
    for sub in ("whatsapp", "drive", "calisma_yedegi", "yuklemeler", "analizler"):
        shutil.rmtree(data_dir / sub, ignore_errors=True)
    wa = data_dir / "whatsapp"
    wa.mkdir(parents=True)
    (wa / "_chat.txt").write_text(CHAT, encoding="utf-8")
    Image.new("RGB", (40, 30), "red").save(wa / "00000005-PHOTO-2025-05-11-09-37-12.jpg")

    docs = data_dir / "drive" / "Deliller" / "Mali"
    docs.mkdir(parents=True)
    (docs / "Kira_Sozlesmesi.md").write_text("Kira bedeli aylık 1.470 € ve otopark 20 €.", encoding="utf-8")
    (docs / "Bordro_Ocak.txt").write_text("Ecenur Öztürk Yiğit Ocak 2026 net maaş 140.688,01 TL", encoding="utf-8")
    album = data_dir / "drive" / "Deliller" / "Album"
    album.mkdir(parents=True)
    for i in range(10):
        Image.new("RGB", (20, 20), (i * 20, 0, 0)).save(album / f"foto_{i}.jpg")

    connection = db.connect()
    ingest.import_whatsapp(connection, full=True)
    ingest.import_documents(connection)
    yield connection
    connection.close()
