# Dava Asistanı

A private, Turkish-language AI assistant for one divorce case (Bakırköy 9. Aile 2026/570 E., Gölcük 2. Aile 2026/494 E.).
The lawyer and the client log in, ask questions, upload petitions, and get answers grounded in the case evidence,
with every fact linked to its source: a WhatsApp message, a document page or a photo.

## How it works

```
Browser (Turkish UI)
   │
   ▼
FastAPI (dava/web.py)
   │
   ├─ 1. Semantic cache (dava/semcache.py) ── repeated stand-alone question? → stored answer, ~$0.0001
   ├─ 2. Router (dava/router.py) ── Luna classifies: hizli → GPT-6 Luna · dengeli → GPT-6.1 Terra · derin → GPT-6.1 Sol
   └─ 3. Agent loop (dava/agent.py, OpenAI Responses API) ──► evidence tools (dava/tools.py) ──► veri/dava.db
                                         (SQLite full-text search over ~110k messages and ~860 documents)
   every step ──► traces + spans (dava/trace.py) ──► /izleme
```

- **No data in git.** Everything under `veri/` (chat export, evidence, database, models) is git-ignored. The repository holds code only.
- **Nothing is stored at OpenAI:** requests use `store=False`; the conversation lives only in `veri/dava.db` and is sent in full
  each time (with the model's reasoning in encrypted form). OpenAI's automatic prompt cache makes the repeated part cheap.
- The model doesn't get the whole archive in its prompt. It gets the instructions, the case summary and a short folder overview,
  then **searches** the evidence with tools (`search_messages`, `read_messages`, `message_stats`, `list_documents`, `search_documents`,
  `read_document`, `view_media`) and can check Turkish statutes and case law on official sites (mevzuat.gov.tr, yargitay.gov.tr, …).
- Answers cite sources as `[M:12345]`, `[B:6 s.12]` or `[F:photo.jpg]`. The UI turns these into chips that open the original in the right-hand panel.
- PDFs uploaded in the chat are read by the model directly **and** saved as new evidence (identical files are detected and not stored twice).
- **Delil rehberi** (`veri/rehber/Delil_Rehberi.md`) explains what each evidence group is and means; the lawyer opens it from the
  sidebar, and the model consults it when asked about an exhibit. Abdulkadir fills in the ✍️ sections.

### Model routing

| Tier | Model (`.env`) | Used for | Measured cost per question |
|---|---|---|---|
| Hızlı | `MODEL_FAST` = gpt-6-luna | one fact, date, amount, document | ~$0.0003–0.001 |
| Dengeli | `MODEL_BALANCED` = gpt-6.1-terra | lists, summaries, chronologies | ~$0.013–0.015 |
| Derin | `MODEL_DEEP` = gpt-6.1-sol (effort `EFFORT_DEEP`) | legal analysis, petition review, drafting, uploads | ~$0.015 and up |

The same fast model also runs the router, the cache judge and the photo descriptions (on the half-price "flex" tier).

File uploads and long pasted text always go deep. If the classifier fails, the question also goes deep: a wrong cheap answer
costs more than an expensive right one. Users can override the tier with the selector next to "Gönder".

### Semantic cache

Embeddings alone are **not safe** for legal questions. In testing, "Ecenur'un Ocak maaşı" and "Ecenur'un Şubat maaşı" scored
0.98 similarity, higher than real paraphrases. A cached answer is reused only if all of these hold:
1. embedding similarity ≥ 0.70 (shortlist only),
2. the same numbers, months and people appear in both questions,
3. the fast model confirms that an answer to one fully answers the other,
4. the evidence hasn't changed since the answer was stored (new document, new chat export, edited summary or prompt).

Only stand-alone first questions without files are cached. Cached answers are labelled in the UI with a "Yeniden yanıtla"
(answer again) button.

### Monitoring (`/izleme`)

Open to users listed in `ADMIN_USERS`. One trace per question, with a span for each step: cache lookup (candidates, judge
verdicts and reasons), router decision (tier and reason), each model call (tokens, cached tokens, estimated cost, status,
service tier), and each tool call (exact input and output). Totals are shown per day, per month and per tier.
Costs are estimates from list prices (`dava/pricing.py`); the OpenAI dashboard is authoritative.

### Interface

- **Sohbet:** chat with the assistant. Research steps collapse into one line ("🔎 Araştırma: N adım"); click it for a numbered list.
- **Belgeler ve deliller:** folder tree with counts, search, type filter, sorting (name, file date, date added, type, size),
  and "Dosya yükle" into any folder under `drive/` or `yuklemeler/` (new folder names are created). Videos (MP4, MOV, MKV)
  play in the browser: non-MP4 containers are copied into an MP4 container on first view (`dava/media.py`, no re-encoding,
  cached in `veri/onizleme/`; the original stays untouched). Seeking works.
- **Avukatla yazışma:** messages and **requests** ("talep") between client and lawyer. A request stays open until it is
  answered with the files ("📎 Dosya yükle ve tamamla") or marked done. Every shared file is saved under `veri/yazisma/`
  and indexed as evidence, so nothing is lost and the assistant can search it (tool `read_correspondence`). The sidebar shows
  unread messages and open requests. "📲 WhatsApp ile haber ver" opens WhatsApp with a ready notice and a link back to
  the page; it appears for everyone who entered a WhatsApp number in their profile.
- **Profilim** (click your name at the bottom of the sidebar): each person manages their own display name (e.g.
  "Avukat Hilal"; shown in chats, correspondence and monitoring instead of the login name), title, WhatsApp number and
  e-mail, changes their password (current password required, at least 12 characters), and sees what the system has
  recorded about them (logins, opened files, uploads, with IP). The login name stays the internal key, so renaming
  changes old messages too. The audit log records which profile fields changed, never their values.
- **Source panel:** citation chips open the original message, page, photo or video on the right; "← Geri" returns to the
  previous view (e.g. back to the Delil rehberi after opening an exhibit from it).

### Turkish law

For legal assessments the instructions require article numbers (TMK m.166/174/169/175, m.202 vd., HMK, 6284, MÖHUK) and
a check of statute text and case law through web search restricted to official sites (mevzuat.gov.tr, yargitay.gov.tr,
anayasa.gov.tr, resmigazete.gov.tr, adalet.gov.tr, …), with the link in the answer. A live test checks this.
(mevzuat.gov.tr can't be reached from the office network over HTTPS, so statute texts aren't stored locally yet.)

## Folder layout

```
bosanma-davasi/
├── dava/                 application code
│   ├── prompt.md         the model's instructions (Turkish): evidence rules, tone, legal scope
│   ├── agent.py          cache → router → tool loop (OpenAI Responses API), streaming, retries
│   ├── llm.py            OpenAI client and structured-output helper
│   ├── router.py         model tier selection
│   ├── semcache.py       guarded semantic answer cache
│   ├── trace.py          traces and spans; pricing.py: cost estimates
│   ├── tools.py          evidence search tools
│   ├── ingest.py         imports WhatsApp + documents (dedupes by content hash)
│   ├── analyze.py        image descriptions and evidence reports
│   ├── correspondence.py client–lawyer messages and requests
│   ├── profiles.py       own profile: display name, WhatsApp number, password, own data
│   ├── media.py          browser-playable video copies
│   ├── web.py            web server and API
│   ├── users.py          login management (command line)
│   └── static/           UI (HTML/CSS/JS, no build step)
├── tests/                unit tests (offline) and live tests (real API)
├── veri/                 ← case data, never committed
│   ├── dava_ozeti.md     case summary given to the model on every question (edit to update)
│   ├── rehber/           Delil_Rehberi.md: what each evidence group means (for the lawyer)
│   ├── whatsapp/         WhatsApp export (_chat.txt + 4,096 media files)
│   ├── drive/            Google Drive evidence (Deliller/, Dilekce/)
│   ├── calisma_yedegi/   backup of the claude.ai working documents
│   ├── yuklemeler/       files uploaded through the UI
│   ├── yazisma/          files shared in the client–lawyer correspondence (by month)
│   ├── onizleme/         MP4 copies of videos for the browser (regenerated on demand)
│   ├── analizler/        AI analysis reports (indexed, marked as not primary evidence)
│   ├── modeller/         embedding model for the cache (~220 MB, downloaded on first use)
│   └── dava.db           search index, users, conversations, traces
├── Dockerfile, docker-compose.yml, Caddyfile   deployment
└── .env.example          settings template
```

## Run locally

```bash
cp .env.example .env            # then set OPENAI_API_KEY, SESSION_SECRET, ADMIN_USERS
uv sync
uv run python -m dava.ingest    # build the search index
uv run python -m dava.users add abdulkadir
uv run python -m dava.users profile abdulkadir --display "Abdulkadir Yiğit" --title Müvekkil   # optional start values
uv run uvicorn dava.web:app --port 8000
# open http://localhost:8000
```

## Adding and analysing evidence

- **In the UI:** "Belgeler ve deliller" → "Dosya yükle" puts files into the chosen folder and makes them searchable at once.
  Files attached in the chat or shared in the correspondence are added too.
- **In bulk:** copy files into `veri/drive/` (any subfolders; the folder becomes the category), then:
  ```bash
  uv run python -m dava.ingest                 # index new/changed files
  uv run python -m dava.analyze describe       # describes new photos/screenshots (~$0.0001 each, flex tier)
  uv run python -m dava.analyze report         # the deep model writes a "new evidence" report to veri/analizler/
  uv run python -m dava.analyze report --resume <id>   # continue an interrupted report without redoing it
  ```
- **Case summary:** edit `veri/dava_ozeti.md`. The model reads it on every question, so put corrected facts and new developments there.

Supported: PDF, JPG/PNG/WEBP/HEIC, DOCX, XLSX, MD/TXT/CSV, and MP4/MOV/MKV/OPUS/M4A/MP3. Videos and voice notes are listed
and playable; their contents become searchable once transcribed (a transcript is a `<file>.txt` next to the media file).

## Tests

```bash
uv run pytest                                          # 72 offline tests, no API calls
RUN_LIVE=1 uv run pytest tests/test_live.py -v -s      # 9 end-to-end tests on real data and API (~$0.25 per run)
```

Browser test (Windows, uses the installed Microsoft Edge; needs `npm install playwright-core` somewhere on `NODE_PATH`):
create a temporary user `ui-test`, start the app, then
`node tests/ui_smoke.cjs http://localhost:8000 ui-test <password> <screenshot-dir>` and afterwards
`uv run python tests/ui_cleanup.py`. It checks 20 things: explorer (tree, filters, sorting, search, upload into a new folder),
video playback and seeking, the guide's back button, sending and closing a request, collapsed research steps, and that the
page has no JavaScript errors. `node tests/ui_profile.cjs …` (same arguments, no AI calls) checks the profile page in
18 steps: validation messages, saving and normalising the phone number, the new name in the sidebar and on the WhatsApp
button, the own-activity list, and a password change with a login using the new password (it changes it back).

The live tests check that each model accepts the request shape, that the router sends simple questions to Luna and
hard ones to Sol, that answers cite sources from the tools, that the cache reuses a paraphrase and refuses a different question,
that switching models inside one conversation works, that a PDF upload works, and that every run is traced. They delete their
conversations afterwards and leave their traces (user `canli-test`) on `/izleme`.

## Deploy (Oracle Cloud "Always Free")

Free ARM server (Ampere A1: up to 2 cores / 12 GB RAM / 200 GB disk under the 2026 limits). The app and all
dependencies run on ARM. Two scripts do the work: `deploy/server-setup.sh` (once, on the server) and `deploy/deploy.sh`
(from WSL, every time you want to upload code or new evidence).

**In the Oracle Console (once):**
1. Sign up at oracle.com/cloud/free. The **home region can't be changed later**; pick one in the EU (e.g. Frankfurt).
2. Recommended: upgrade the account to **Pay As You Go**. Always Free resources stay free, but idle free instances are
   no longer reclaimed and ARM capacity is easier to get. Set a budget alert at €1.
3. Compute → Instances → Create: image **Canonical Ubuntu 24.04**, shape **VM.Standard.A1.Flex** (2 OCPU, 12 GB),
   boot volume 100 GB, public IPv4 on. Paste the public key from `~/.ssh/oracle_dava.pub`.
   If it says "Out of capacity", try another availability domain or retry later.
4. Networking → the instance's subnet → Security List → add ingress rules: TCP **80** and **443** from `0.0.0.0/0`.

**From WSL in the project folder:**
```bash
scp -i ~/.ssh/oracle_dava deploy/server-setup.sh ubuntu@<IP>: && ssh -i ~/.ssh/oracle_dava ubuntu@<IP> bash server-setup.sh
deploy/deploy.sh <IP>                     # uploads code + ~5 GB data, builds, starts, checks HTTPS
ssh -t -i ~/.ssh/oracle_dava ubuntu@<IP> 'cd bosanma-davasi && docker compose exec app python -m dava.users add avukat'
ssh -i ~/.ssh/oracle_dava ubuntu@<IP> 'cd bosanma-davasi && docker compose exec -T app python -m dava.users profile avukat --display "Avukat …" --title Avukat'
```
New users then set their WhatsApp number and password themselves under "Profilim". (`dava.users add` on an existing
name resets the password and keeps the profile.)
The site is served at `https://<IP-with-dashes>.sslip.io` (e.g. `https://141-147-1-2.sslip.io`); Caddy obtains the
certificate automatically. Re-running `deploy/deploy.sh` sends only changes, keeps the server's database and `.env`,
and indexes new evidence on the server.

Both scripts were tested against a stand-in Ubuntu 24.04 server with Oracle's default firewall rules (firewall opening,
re-run safety, full 5 GB upload, database integrity, `.env` permissions, second run preserving server data).
The Docker build itself runs for the first time on the real ARM server.

### Running the container on the company network

The office network inspects HTTPS with its own root certificate, so inside Docker the API call fails with
`CERTIFICATE_VERIFY_FAILED`. For local tests only, mount the WSL certificate bundle:
`-e SSL_CERT_FILE=/etc/ssl/certs/host-ca.crt -v /etc/ssl/certs/ca-certificates.crt:/etc/ssl/certs/host-ca.crt:ro`.
The Oracle server doesn't need this.

## Security notes

- Only accounts created with `dava.users` can log in. There is no sign-up. Pages are marked `noindex`. `/izleme` is admin-only.
- All evidence stays on your server. Questions and the evidence the model reads are sent to the OpenAI API to produce answers
  (`store=False`: OpenAI doesn't keep the conversation; its standard abuse-monitoring retention still applies).
- Use a **personal** OpenAI account for this case, not an employer's.
- Back up `veri/dava.db` regularly; it holds the conversations and traces.

## Roadmap

- [ ] Transcribe voice notes and videos offline (Whisper) so they become searchable
- [ ] Extract still frames from videos for description
- [ ] Export answers and drafts as Word/PDF
- [ ] Nightly backup of `veri/dava.db` to a second location
