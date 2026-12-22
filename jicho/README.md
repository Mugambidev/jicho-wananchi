# Jicho la Wananchi — Kenya Civic Tracker

> *"The People's Eye"* — tracking what Kenya's government does, in plain language.

Jicho la Wananchi scrapes bills, Kenya Gazette notices and executive actions from official
sources. It uses Claude to summarise each one in plain English and Kiswahili, and serves them
through a public dashboard and an open JSON API.

---

## Screenshots

| Overview | Bills |
|---|---|
| ![Overview](../docs/screenshots/1-overview.png) | ![Bills](../docs/screenshots/2-bills.png) |
| **Impact projections** | **Gazette & executive** |
| ![Projections](../docs/screenshots/3-projections.png) | ![Gazette](../docs/screenshots/4-gazette.png) |
| **2027 scorecard** | **On a phone** |
| ![Scorecard](../docs/screenshots/5-scorecard.png) | ![Mobile](../docs/screenshots/6-mobile.png) |

*Screenshots show the curated seed data, without AI summaries. The live site also lists the bills
and State House releases scraped each night.*

## How it works

```
parliament.go.ke · kenyalaw.org · president.go.ke
        │  app/scrapers/        one module per source; honours robots.txt + crawl delay
        ▼
   SQLite or PostgreSQL         app/db.py + app/repository.py (change detection, upserts)
        │
        │  app/summariser.py    Claude, structured JSON output, EN + SW, concurrent
        ▼
   FastAPI (app/main.py)        JSON API + dashboard (app/templates, app/static)
```

- **Pipeline** (`app/pipeline.py`): seed → scrape → summarise. It runs nightly at 02:00 EAT, on
  first boot, or on demand. A database lock ensures only one copy runs, however many web
  instances you have.
- **Curated seed data** (`data/seed/*.json`) is loaded into empty tables, so the site has
  content before the first scrape succeeds. These rows carry `origin: "curated"`, the dashboard
  labels them "Curated", and scrapers never overwrite them.
- **Re-summarising**: when a bill's title or text changes, its summary is cleared and
  regenerated. A status change (e.g. committee → passed) keeps the summary.
- **Failure handling**: if a source is down, that is logged and the other sources still run. If
  a summary fails, it is retried on later runs, up to `SUMMARISER_MAX_ATTEMPTS`. With no API key,
  the site still serves titles, dates and links to the official documents.
- **Bill PDFs**: Parliament publishes bills as scanned PDFs with no text layer. For bills without
  text, the summariser uploads the official PDF through the Files API (one-hour expiry, deleted
  after use) and Claude reads the scanned pages directly.

## Run locally

```bash
cd jicho
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # optionally add ANTHROPIC_API_KEY and ADMIN_SECRET
uvicorn app.main:app --reload
```

Open http://localhost:8000. Interactive API docs are at http://localhost:8000/docs.

Run the tests and linter:

```bash
pytest
ruff check .
```

To run the same tests against Postgres:

```bash
TEST_DATABASE_URL=postgresql://user:pass@localhost/jicho_test pytest
```

Run the pipeline once without the web server (useful as a cron job):

```bash
python -m app.worker --once
```

## Deploy

### Render (recommended)

`render.yaml` at the repository root defines a web service plus a managed Postgres database.

1. In Render: **New → Blueprint**, then pick this repository.
2. Paste your `ANTHROPIC_API_KEY` when prompted (from https://console.anthropic.com).
   `ADMIN_SECRET` is generated automatically.
3. Deploy. The first boot seeds the curated data immediately, then runs the first scrape and
   summarise in the background.

The web service uses the paid `starter` plan because free instances sleep and would miss the
nightly run. Check current plan names and prices on Render before deploying.

### Docker (any host)

```bash
docker build -t jicho-wananchi jicho
docker run -p 8000:8000 -v jicho-data:/data \
  -e ANTHROPIC_API_KEY=... -e ADMIN_SECRET=... jicho-wananchi
```

By default the image keeps SQLite at `/data/jicho.db`; mount a volume there. Set
`DATABASE_URL` to use Postgres instead.

### Scaling

| Traffic | Setup |
|---|---|
| Small | One instance, SQLite on a persistent disk |
| Medium | Postgres + several web instances (`WEB_CONCURRENCY` workers each). The pipeline lock prevents duplicate runs |
| Large | Same, plus `RUN_SCHEDULER=false` on web instances and one `python -m app.worker` process. Put a CDN in front: every public GET sends `Cache-Control: public, max-age=60` |

## API

| Endpoint | Description |
|---|---|
| `GET /` | Public dashboard |
| `GET /api/stats` | Counts by status and sector, days to the election, last run per source |
| `GET /api/bills` | Bills. Query: `status`, `sector`, `q` (search), `limit` (≤200), `offset`. Returns `total` for paging |
| `GET /api/bills/{id}` | Single bill |
| `GET /api/gazette` | Gazette notices (`limit`, `offset`) |
| `GET /api/executive` | Executive actions (`limit`, `offset`) |
| `GET /api/parliament/mps` | MP records |
| `GET /api/projections/{2027\|2030\|2035\|2045}` | Impact projections |
| `GET /api/scorecard` | 2027 election scorecard |
| `GET /api/health` | Liveness |
| `GET /api/ready` | Readiness (checks the database) |
| `POST /api/admin/run-pipeline` | Start scrape + summarise (admin) |
| `GET /api/admin/status` | Pipeline state, last runs, counts (admin) |

Admin endpoints take the secret in a header, never in the URL:

```bash
curl -X POST https://YOUR-APP/api/admin/run-pipeline \
  -H "Authorization: Bearer $ADMIN_SECRET"
```

## Configuration

All settings are environment variables; see `.env.example` and `app/config.py`.

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Turns on AI summaries |
| `ADMIN_SECRET` | — | Turns on admin endpoints |
| `DATABASE_URL` | local SQLite | `postgresql://…` for multi-instance deployments |
| `RUN_SCHEDULER` | `true` | Run the nightly job inside the web process |
| `SUMMARISER_MODEL` | `claude-opus-5-5` | Claude model for summaries |
| `SUMMARISER_EFFORT` | `medium` | `low` is cheaper for short notices |
| `SUMMARISER_CONCURRENCY` | `4` | Parallel summary requests |
| `SUMMARISER_MAX_PDF_MB` | `100` | Larger bill PDFs are not summarised |
| `AI_INPUT_BLOCKED_HOSTS` | Kenya Law hosts | Content from these sites is never sent to an AI model |
| `GAZETTE_SOURCE_URL` | Kenya Law gazettes | Gazette listing; skipped while its robots.txt disallows access |
| `SCRAPER_INSECURE_HOSTS` | `[]` | Hosts with a broken TLS chain; verification is skipped for these only |
| `ELECTION_DATE` | `2027-08-10` | Update when the IEBC confirms the date |
| `CORS_ORIGINS` | — | JSON list of origins allowed to call the API from browsers |

## Updating content

- **Scorecard / projections**: edit `data/scorecard.json` or `data/projections.json`, then push.
- **Curated bills and notices**: edit `data/seed/*.json`. Seeds load only into empty tables;
  to change rows already in production, update them in the database.
- **Re-run now**: `POST /api/admin/run-pipeline` (see above).

## Data sources

Checked against the live sites in December 2026. Every request honours the site's robots.txt
(disallowed paths and `Crawl-delay`), and the AI summariser respects each site's content
signals.

| Source | What we take | AI summaries |
|---|---|---|
| [parliament.go.ke](https://www.parliament.go.ke/the-national-assembly/house-business/bills) bills page | Bill titles, bill numbers, official PDFs | Yes, from the official PDF |
| [new.kenyalaw.org/bills](https://new.kenyalaw.org/bills/) | Publication date and house (National Assembly / Senate) only | **No**: robots.txt sets `ai-input=no` |
| [president.go.ke/news](https://www.president.go.ke/news/) | Press release headline, date and text | Yes (no AI-input restriction is published) |
| Kenya Gazette (new.kenyalaw.org/gazettes) | Nothing: robots.txt disallows `/gazettes/` | n/a; curated notices are shown |

Scraped bills are marked **Published** (printed and gazetted), because neither listing gives the
reading stage. Senate bills listed only on Kenya Law show their title, date and a link, with no
summary.

## Non-partisan commitment

This platform:

- shows **facts only**: no scores, no ratings, no editorial positions
- links to the source of every scraped item
- gives both English and Kiswahili summaries
- is open source and open data
- carries no advertising

---

*Built for every Kenyan citizen. Jicho la Wananchi — The People's Eye.*
