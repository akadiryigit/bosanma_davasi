"""Analyse evidence with the AI after it has been imported.

    python -m dava.analyze describe [--folder TEXT] [--limit N]
        The fast model describes every photo/screenshot that has no description
        yet; the description becomes searchable.

    python -m dava.analyze report [--title TEXT] [--question TEXT] [--resume SOHBET_ID]
        The deep model works through the evidence with the same tools as the chat
        and writes a report to veri/analizler/, which is then indexed as a document.
        If a run is interrupted, --resume continues it without redoing the work.

Descriptions use OpenAI's half-price "flex" tier (slower, fine for background work).
Every run is traced and shows up on /izleme.
"""
import argparse
import asyncio
from datetime import date

import openai

from . import config
from .agent import answer
from .db import connect
from .ingest import index_document
from .llm import get_client
from .text import normalize
from .tools import view_media
from .trace import Trace

DESCRIBE_MODEL = config.MODEL_FAST
CONCURRENCY = 8
_flex_available = True  # switched off for the run if the model rejects the flex tier

DESCRIBE_PROMPT = """Bu görsel bir boşanma davasında delil klasöründe bulunuyor (klasör: {folder}).
Görselde ne olduğunu nesnel ve kısa biçimde Türkçe tarif et:
- Belge veya ekran görüntüsüyse: türü, tarih(ler), tutar(lar), kişi/firma adları ve okunabilen önemli metin (aynen).
- Fotoğrafsa: yer, kişi sayısı, nesneler, evin durumu gibi görünen olgular.
Yorum, tahmin veya değerlendirme yapma; okunamayan yeri "okunamıyor" diye belirt. En fazla 90 kelime."""

DEFAULT_REPORT = """Google Drive'dan dosyaya yeni eklenen delilleri (drive/ klasörü) incele ve avukat için bir "Yeni Deliller Analizi" hazırla.

1. Dava özetindeki "Açık kalan öncelikli noktalar" ve "Temin edilecek deliller" listelerini madde madde ele al: her biri için yeni bir delil var mı, varsa ne gösteriyor, nokta kapanıyor mu, kısmen mi kapanıyor, hâlâ açık mı?
2. Yeni delillerde dava özetinde veya önceki beyanlarda yer almayan önemli olguları listele (tarih, tutar, belge numarasıyla).
3. Yeni deliller ile önceki beyanlar (calisma_yedegi ve Dilekce) arasında çelişki veya tutarsızlık varsa göster.
4. Hâlâ eksik olan veya dosyada bulunmayan belgeleri (ör. karşı taraftan gelen dilekçeler) belirt.
5. Avukata sorulması gereken soruları ekle.

Her olguyu kaynağıyla göster. Belgeleri gerçekten açıp oku; yalnızca dosya adına dayanarak sonuç çıkarma. Videoların dökümü henüz yok; içerikleri hakkında yorum yapma, yalnızca varlıklarını ve dosya bilgilerini belirt."""


async def _describe_one(client, sem, conn, trace, doc) -> bool:
    global _flex_available
    async with sem:
        parts = view_media(conn, doc["path"])
        if not isinstance(parts, list):
            return False
        prompt = DESCRIBE_PROMPT.format(folder=doc["category"])
        with trace.span("llm", f"describe B:{doc['id']}", input={"path": doc["path"]}) as span:
            request = dict(model=DESCRIBE_MODEL, reasoning={"effort": "low"}, max_output_tokens=2000, store=False,
                           input=[{"role": "user", "content": [parts[0], {"type": "input_text", "text": prompt}]}])
            try:
                try:
                    response = await client.responses.create(**request, **({"service_tier": "flex"} if _flex_available else {}))
                    span.flex = _flex_available
                except openai.BadRequestError as e:
                    if not _flex_available or "service_tier" not in str(e):
                        raise
                    _flex_available = False  # model has no flex tier: pay standard price
                    response = await client.responses.create(**request)
            except openai.APIError as e:
                span.error = f"{type(e).__name__}: {e}"
                return False
            span.set_usage(response.model, response.usage)
            text = response.output_text.strip()
            span.output = text
            if response.status != "completed" or not text:
                span.error = f"status={response.status}"
                return False
        _save_description(conn, doc, text)
        return True


def _save_description(conn, doc, text: str) -> None:
    conn.execute("UPDATE documents SET description = ? WHERE id = ?", (text, doc["id"]))
    page = conn.execute("SELECT id FROM doc_pages WHERE doc_id = ? AND page = 0", (doc["id"],)).fetchone()
    if page:
        conn.execute("UPDATE doc_pages SET text = ? WHERE id = ?", (text, page["id"]))
        conn.execute("DELETE FROM doc_fts WHERE rowid = ?", (page["id"],))
        conn.execute("INSERT INTO doc_fts(rowid, norm) VALUES (?, ?)", (page["id"], normalize(f"{doc['title']} {text}")))
    conn.commit()


async def describe(folder: str | None, limit: int | None) -> None:
    conn = connect()
    sql = "SELECT * FROM documents WHERE kind = 'image' AND description = ''"
    args: list = []
    if folder:
        sql += " AND path LIKE ?"
        args.append(f"%{folder}%")
    docs = conn.execute(sql + " ORDER BY id" + (" LIMIT ?" if limit else ""), args + ([limit] if limit else [])).fetchall()
    print(f"{len(docs)} görsel tarif edilecek ({DESCRIBE_MODEL}, {CONCURRENCY} paralel)")
    trace = Trace(conn, user="sistem", question=f"Görsel tarifleri ({len(docs)} adet)", kind="analyze")
    trace.update(tier="analiz", model=DESCRIBE_MODEL)
    sem = asyncio.Semaphore(CONCURRENCY)
    client = get_client()
    results = []
    jobs = [_describe_one(client, sem, conn, trace, d) for d in docs]
    for done, coro in enumerate(asyncio.as_completed(jobs), start=1):
        results.append(await coro)
        if done % 50 == 0 or done == len(docs):
            print(f"  {done}/{len(docs)}")
    failed = results.count(False)
    trace.finish("ok" if not failed else "error", f"{failed} görsel tarif edilemedi" if failed else None)
    cost = conn.execute("SELECT cost_usd FROM traces WHERE id = ?", (trace.id,)).fetchone()[0]
    print(f"Bitti: {len(docs) - failed} başarılı, {failed} başarısız, tahmini maliyet ${cost:.3f} (iz #{trace.id})")


async def report(title: str, question: str, resume: int | None = None) -> None:
    conn = connect()
    if resume:
        # Continue an interrupted run: the work so far is in the conversation history
        row = conn.execute("SELECT title FROM conversations WHERE id = ? AND user_name = 'sistem'", (resume,)).fetchone()
        if not row:
            raise SystemExit(f"Sistem sohbeti #{resume} bulunamadı.")
        conv_id, title = resume, row["title"]
        question = "İnceleme yarıda kesildi. Kaldığın yerden devam et ve raporun tamamını baştan sona eksiksiz yaz."
    else:
        conv_id = conn.execute("INSERT INTO conversations(user_name, title) VALUES ('sistem', ?)", (title,)).lastrowid
        conn.commit()
    content = [{"type": "input_text", "text": f"[Yazan: sistem]\n{question}"}]
    parts = []
    async for event in answer(conn, conv_id, content, user="sistem", question=question, has_files=False, mode="derin"):
        if event["t"] == "text":
            parts.append(event["v"])
        elif event["t"] == "tool":
            print(f"  · {event['label']} {event['detail']}")
        elif event["t"] == "retry":
            parts = ["".join(parts)[: -event["drop"] or None]]
        elif event["t"] == "error":
            raise SystemExit(f"Analiz başarısız: {event['v']}\n"
                             f"Devam etmek için: python -m dava.analyze report --resume {conv_id}")
    config.ANALYSIS_DIR.mkdir(parents=True, exist_ok=True)
    path = config.ANALYSIS_DIR / f"{date.today().isoformat()}_{title.replace(' ', '_')}.md"
    path.write_text(f"# {title}\n\n_Yapay zekâ analizi ({date.today():%d.%m.%Y}); birincil delil değildir._\n\n{''.join(parts)}",
                    encoding="utf-8")
    doc_id = index_document(conn, path, note="Yapay zekâ analizi")
    cost = conn.execute("SELECT cost_usd FROM traces WHERE conv_id = ? ORDER BY id DESC", (conv_id,)).fetchone()[0]
    print(f"Rapor: {path} [B:{doc_id}] — sohbet #{conv_id}, tahmini maliyet ${cost:.2f}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("describe")
    d.add_argument("--folder")
    d.add_argument("--limit", type=int)
    r = sub.add_parser("report")
    r.add_argument("--title", default="Drive Delilleri Analizi")
    r.add_argument("--question", default=DEFAULT_REPORT)
    r.add_argument("--resume", type=int, metavar="SOHBET_ID", help="yarıda kalan raporu bu sohbetten sürdür")
    args = ap.parse_args()
    if args.cmd == "describe":
        asyncio.run(describe(args.folder, args.limit))
    else:
        asyncio.run(report(args.title, args.question, args.resume))


if __name__ == "__main__":
    main()
