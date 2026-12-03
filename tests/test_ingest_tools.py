from PIL import Image

from dava import ingest, tools
from dava.text import fts_query, normalize


def test_normalize_folds_turkish():
    assert normalize("KARDEŞİM Işık Ğüçö") == "kardesim isik guco"
    assert fts_query("kardeş okul") == '"kardes"* "okul"*'
    assert fts_query("a b", any_term=True) == '"a"* OR "b"*'
    assert fts_query("!!!") is None


def test_parse_chat(conn):
    rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM messages")}
    assert len(rows) == 8
    multi = next(r for r in rows.values() if "taksit" in r["text"])
    assert multi["sender"] == "Abdulkadir"           # "Yiğit" spelling folded to the same person
    assert multi["text"].endswith("ikinci satır burada")  # continuation line kept
    photo = next(r for r in rows.values() if r["attachment"])
    assert photo == {**photo, "kind": "attachment", "text": "Giriş kapısı",
                     "attachment": "00000005-PHOTO-2025-05-11-09-37-12.jpg", "ts": "2025-05-11T09:38:06"}
    kinds = sorted(r["kind"] for r in rows.values())
    assert kinds.count("call") == 1 and kinds.count("deleted") == 1 and kinds.count("system") == 1


def test_reimport_is_idempotent_and_dedupes(conn, data_dir):
    before = conn.execute("SELECT count(*) FROM documents").fetchone()[0]
    ingest.import_documents(conn)
    assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == before
    # an identical copy elsewhere is not indexed twice
    copy = data_dir / "calisma_yedegi" / "Kira_kopya.md"
    copy.parent.mkdir(parents=True)
    copy.write_bytes((data_dir / "drive/Deliller/Mali/Kira_Sozlesmesi.md").read_bytes())
    ingest.import_documents(conn)
    assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == before
    # deleting a file removes it and its search entries
    copy.unlink()
    (data_dir / "drive/Deliller/Mali/Bordro_Ocak.txt").unlink()
    ingest.import_documents(conn)
    assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == before - 1
    assert "Sonuç yok" in tools.search_documents(conn, "maaş")
    assert conn.execute("SELECT count(*) FROM doc_fts").fetchone()[0] == conn.execute("SELECT count(*) FROM doc_pages").fetchone()[0]


def test_long_markdown_is_split_into_sections(conn, data_dir):
    guide = data_dir / "drive" / "Rehber.md"
    body = "x " * 1000
    guide.write_text(f"# Rehber\n\nGiriş\n\n## 1. Düğün\n{body}\n\n## 2. Satılan eşyalar\nMunichhaus {body}", encoding="utf-8")
    ingest.import_documents(conn)
    hit = tools.search_documents(conn, "Munichhaus")
    assert "s.3]" in hit  # the section, not the whole file
    doc_id = int(hit.split("[B:")[1].split()[0])
    assert conn.execute("SELECT pages FROM documents WHERE id = ?", (doc_id,)).fetchone()[0] == 3


def test_search_messages_filters(conn):
    out = tools.search_messages(conn, "KARDES okul")
    assert "[M:" in out and "Kardeşimin" in out
    assert "Sonuç yok" in tools.search_messages(conn, "kardeş", sender="Ecenur")
    assert "Sonuç yok" in tools.search_messages(conn, "kardeş", date_to="2025-04-09")
    assert "1 eşleşme" in tools.search_messages(conn, "kardeş", date_from="2025-04-10", date_to="2025-04-10")
    any_hit = tools.search_messages(conn, "helal yokkelime", any_term=True)
    assert "helal" in any_hit


def test_read_messages_context_and_range(conn):
    target = conn.execute("SELECT id FROM messages WHERE text LIKE 'Giriş%'").fetchone()["id"]
    out = tools.read_messages(conn, around_id=target, before=1, after=1)
    assert out.count("[M:") == 3 and "[F:00000005-PHOTO" in out
    rng = tools.read_messages(conn, date_from="2025-05-11", date_to="2025-05-11")
    assert "(Voice call. 12 min)" in rng and "(This message was deleted.)" in rng


def test_message_stats(conn):
    out = tools.message_stats(conn, "2025-05-01", "2025-05-31", "day")
    assert "2025-05-11 | Ecenur | 0 | 1 | 0 | 1" in out


def test_documents_catalog_collapses_large_media_folders(conn):
    catalog = tools.list_documents(conn)
    assert "10 medya dosyası (10 image)" in catalog
    assert "foto_3" not in catalog
    assert "Kira Sozlesmesi" in catalog
    expanded = tools.list_documents(conn, category="Album")
    assert "foto 3" in expanded


def test_search_and_read_document(conn):
    hit = tools.search_documents(conn, "otopark")
    assert "[B:" in hit and "1.470 €" in hit          # snippet shows original text, not folded
    doc_id = int(hit.split("[B:")[1].split()[0])
    assert "1.470 €" in tools.read_document(conn, doc_id)


def test_view_media_returns_image_block(conn, data_dir):
    out = tools.view_media(conn, "00000005-PHOTO-2025-05-11-09-37-12.jpg")
    assert out[0]["type"] == "input_image" and out[0]["image_url"].startswith("data:image/jpeg;base64,")
    assert "[M:" in out[1]["text"]
    big = data_dir / "whatsapp" / "big.png"
    Image.new("RGB", (4000, 3000)).save(big)
    import base64, io
    data_url = tools.view_media(conn, "big.png")[0]["image_url"]
    img = Image.open(io.BytesIO(base64.b64decode(data_url.split(",", 1)[1])))
    assert max(img.size) <= tools.MAX_IMAGE_SIDE


def test_resolve_media_blocks_path_traversal(conn, data_dir):
    (data_dir.parent / "secret.txt").write_text("x")
    for bad in ["../secret.txt", "../../etc/passwd", "/etc/passwd", "F:../dava.db", "whatsapp/../../secret.txt"]:
        path = tools.resolve_media(bad)
        assert path is None or path.is_relative_to(data_dir), bad
    assert tools.resolve_media("../secret.txt") is None


def test_run_tool_validates_input(conn):
    assert tools.run_tool(conn, "search_messages", {"q": "x"})[1] is True
    assert tools.run_tool(conn, "nope", {})[1] is True
    assert tools.run_tool(conn, "search_messages", "not a dict")[1] is True
    content, err = tools.run_tool(conn, "read_document", {"doc_id": "abc"})
    assert err is True
    content, err = tools.run_tool(conn, "search_messages", {"query": "helal"})
    assert err is False and "Hakkımı" in content
