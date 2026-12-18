# Drawing Analyzer

Upload an engineering drawing (PDF, SVG, DXF or a scanned image), get the title block, parts list and
callouts out as database rows that point back to where they sit on the sheet, then compare two revisions
and see what changed, both in the data and in the geometry.

Built for the Moksh Tech take home assignment "Engineering Drawing Analyzer, BOM Extractor & Revision Diff
Engine". The design and trade offs are in [ARCHITECTURE.md](ARCHITECTURE.md).

## What it does

* **Reads** vector PDF, SVG, DXF, PNG, JPG and TIFF, multi page files included. Vector text is taken from the
  file as is; scans go through tiled OCR so 1.5 mm text on a large sheet is not lost.
* **Extracts** part number, revision, material, scale, units, drawn by and date from the title block, every
  parts list row (with parent and child items for assemblies), and dimensions, tolerances, hole and thread
  callouts, GD&T frames and notes. Every value keeps its sheet number and box.
* **Searches** parts across all drawings by part number, material, parent item, revision or free text.
* **Compares** Rev A and Rev B: title block and parts list changes in plain words ("Item 2 (ISO4017-M6x20):
  qty 4 to 6.") and changed areas on the drawing marked as added, removed or moved.
* **Shows** each sheet in a deep zoom viewer with boxes for the title block fields, parts list rows,
  balloons and callouts. The diff page puts both revisions side by side with the changes drawn on each.
* **Corrections** can be made inline. The original extracted value is kept, and every edit is logged with
  who, when, old value, new value and reason.

The LLM is optional. Without an API key everything runs on the deterministic pipeline (that is how the tests
run). With a Gemini, Groq or OpenRouter key, low confidence crops of the title block or parts list are sent
to the model to fill gaps.

## Running it

You need Docker with Compose.

```bash
cp .env.example .env        # optional, add an API key if you have one
docker compose up --build
```

Then open http://localhost:3000. The API is on http://localhost:8000 (docs at `/docs`).

Drop a couple of files from `samples/` on the upload box, for example `samples/bracket/BR-1042_revA.pdf` and
`BR-1042_revB.pdf`. When both show "done", tick them and press Compare.

More workers: `docker compose up --scale worker=3`.

### Without Docker

Needs Python 3.12, Node 22 and a Postgres 16 database.

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
# rapidocr pulls in full opencv; keep only the headless build
pip uninstall -y opencv-python && pip install --force-reinstall --no-deps opencv-python-headless==5.1.0.95

export DATABASE_URL=postgresql+psycopg://drawings:drawings@localhost:5432/drawings
uvicorn app.main:app --reload          # terminal 1
python -m app.worker                   # terminal 2

cd ../frontend && npm install && npm run dev   # terminal 3
```

## Live demo

https://drawing-analyzer-bhautikprajapati.vercel.app

The home page has buttons that load a sample Rev A/Rev B pair (bracket, gearbox, scanned flange, DXF bracket
and the FloorPlanCAD sheet), so you can see a full analysis and diff without uploading anything.

How it runs on Vercel:

* **Web**: the Next.js app is its own Vercel project. It forwards `/api` and `/tiles` to the API project.
* **API**: the FastAPI app runs as one Python function (`api/index.py`, `vercel.json`).
* **Database**: a free Neon Postgres holds the data, the job queue and the files (uploads, page renders and
  viewer tiles), because a function's disk does not outlive the request.
* **Jobs**: there is no always on worker on Vercel. With `INLINE_JOBS=1` every status call the UI makes
  while it polls runs the next queued job step. Steps are still checkpointed, so nothing is lost if a call
  times out. Locally and in Docker the normal worker does this instead.

Limits of the hosted copy: uploads go through Vercel's 4.5 MB request limit (the local setup takes 200 MB),
the first request after a quiet spell takes a few seconds to start, and the LLM fallback is off unless you
set `LLM_MODE=live` and a provider key in the API project's settings. The Vercel build uses the 1.x PyMuPDF
and 4.x OpenCV packages (root `requirements.txt`) to stay under the 500 MB function size; the same tests pass
on both sets.

For a host that runs one container, the root `Dockerfile` builds the web app, API, worker and a private
Postgres into a single image (`docker build -t drawing-analyzer . && docker run -p 3000:3000 drawing-analyzer`).
Set `DATABASE_URL` to use a hosted database instead.

## Tests

```bash
cd backend
DATABASE_URL=postgresql+psycopg://drawings:drawings@localhost:5432/drawings_test python -m pytest -v
```

Or inside Docker:

```bash
docker compose exec db psql -U drawings -c "create database drawings_test"
docker compose run --rm -e DATABASE_URL=postgresql+psycopg://drawings:drawings@db:5432/drawings_test api python -m pytest -v
```

`tests/test_accuracy.py` runs the pipeline over every sample and checks it against the truth files.
`tests/test_api.py` uploads files through the API, runs the queue, searches, corrects a value and runs a
diff against a real Postgres. The API tests skip if no database is reachable. CI runs all of it on every
push (`.github/workflows/ci.yml`).

For a readable report instead of pass or fail:

```bash
python -m app.eval.score          # extraction per drawing
python -m app.eval.score diff     # revision diff per pair
```

### Current results (LLM off)

| | Result |
|---|---|
| Title block, each of the 8 fields, 10 drawings | 100% |
| Parts list rows found | 53 of 53, no extra rows |
| Parts list cell accuracy | 100% on vector files, 95% on the scans |
| Callout recall | 100% except the Rev B scan, 86% (one Ø80 tolerance with a leader through it) |
| Diff, metadata and parts list changes found | 100% on vector pairs, 90% on the scan pair |
| Diff, changed areas found and typed correctly | 100% on all 7 pairs, the real FloorPlanCAD sheet included |

## Sample test pack

Everything in `samples/` is generated by `scripts/make_samples.py`, so the truth is exact. Each drawing has
a `<name>.truth.json` with its title block, parts list and callouts, and `expected_changes.json` lists what
changed between Rev A and Rev B.

| Folder | Files | What it covers |
|---|---|---|
| `bracket/` | Rev A and B as PDF and DXF | Single part. Material change, qty 4 to 6, two added holes, the centre bore moved 10 mm, tighter tolerance |
| `flange/` | Rev A and B as 2 sheet PDF and as 2 page scanned TIFF | Scan with blur, speckle and skew, item added and removed, renumbered list, hole count change |
| `gearbox/` | Rev A and B assembly PDF | Nested parts list (2, 2.1, 2.2), balloons linked to items, a new gasket row and a changed bearing |
| `floorplan/` | Rev A and B as SVG and PNG | FloorPlanCAD style plan: a removed door, a moved table, an added wardrobe |
| `floorplancad/` | Rev A and B as PNG | A real sheet from FloorPlanCAD (test split, 0001-0023): dining set removed, armchair moved, cabinet added |

`floorplancad/fpc_0001-0023_revA.png` is taken as is from the
[FloorPlanCAD dataset](https://huggingface.co/datasets/Voxel51/FloorPlanCAD) (CC BY-SA 4.0). The dataset has
single sheets only, so Rev B is made from it by `scripts/make_floorplancad_revb.py`, which also prints the
boxes used in `expected_changes.json`. The `floorplan/` pair is a hand made plan in the same SVG layout
(plain paths and lines, no text layer) so the vector diff has a floor plan too. DeepCAD and ABC are 3D
datasets and this build is 2D only.

## API

| Method | Path | |
|---|---|---|
| POST | `/api/documents` | Upload a file (multipart `file`, optional `name`). Starts an analyze job |
| GET | `/api/documents` | List documents with status |
| GET | `/api/documents/{id}` | Sheets, title block, parts list, callouts, each with `sheet` and `bbox` |
| GET | `/api/documents/{id}/file` | Original file |
| POST | `/api/documents/{id}/reprocess` | Run extraction again |
| DELETE | `/api/documents/{id}` | Remove a document |
| GET | `/api/documents/{id}/audit` | Correction history |
| GET | `/api/documents/{id}/llm-calls` | Every LLM call made for this document |
| GET | `/api/bom` | Search parts: `part_number`, `material`, `parent`, `q`, `revision`, `document_id`, `limit`, `offset` |
| PATCH | `/api/title-block/{id}` | Correct a field: `{"value", "reason", "user"}` |
| PATCH | `/api/bom/{id}` | Correct a row: any of `part_number`, `description`, `qty`, `material` |
| PATCH | `/api/callouts/{id}` | Correct a callout's text |
| POST | `/api/diffs` | Compare two documents: `{"doc_a": 1, "doc_b": 2}` |
| GET | `/api/diffs/{id}` | Diff result and summary |
| GET | `/api/jobs` | Jobs, filter with `status` |
| POST | `/api/jobs/{id}/retry` | Retry a failed job |

Examples:

```bash
curl -F file=@samples/gearbox/GB-3000_revA.pdf localhost:8000/api/documents
curl "localhost:8000/api/bom?material=steel"
curl "localhost:8000/api/bom?parent=2&revision=A"
curl -X PATCH localhost:8000/api/bom/7 -H 'content-type: application/json' \
     -d '{"qty": 6, "reason": "checked against model", "user": "bhautik"}'
curl -X POST localhost:8000/api/diffs -H 'content-type: application/json' -d '{"doc_a": 1, "doc_b": 2}'
```

## Configuration

All settings are environment variables, see `.env.example`. The ones that matter most:

| Variable | Default | |
|---|---|---|
| `LLM_MODE` | `live` | `live` calls providers, `replay` only answers from the cache, `off` never calls |
| `LLM_PROVIDERS` | `gemini,groq,openrouter` | Order to try. A provider without a key is skipped |
| `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY` | empty | Free tier keys work |
| `GEMINI_RPM`, `GEMINI_DAILY` | 10, 250 | Kept under the free tier limits. Same for the other providers |
| `RENDER_DPI` | 200 | Render resolution for PDF and SVG pages |
| `MAX_UPLOAD_MB` | 200 | Upload size limit |

## Project layout

```
backend/app/
  main.py            FastAPI routes
  jobs.py, worker.py job queue on Postgres, checkpointed steps
  models.py          tables: document, sheet, job, job_step, title_block_field, bom_item, callout,
                     diff_run, audit_log, llm_call
  pipeline/
    loaders.py       PDF, SVG, DXF and raster into sheets with words, lines and circles
    ocr.py           tiled OCR, rotated pass, single cell reads
    tables.py        ruled table and cell detection
    titleblock.py    title block fields
    bom.py           parts list header mapping and rows
    callouts.py      dimensions, tolerances, holes, threads, GD&T, notes, balloons
    llm.py           provider gateway with cache, rate limits and fallback
    diff.py          revision comparison and summary
    tiles.py         Deep Zoom tiles for the viewer
  eval/score.py      accuracy scoring against samples/
backend/tests/       unit, accuracy and API tests
frontend/            Next.js app with OpenSeadragon viewer
samples/             Rev A / Rev B test pack and truth files
scripts/             sample generator
```

## Requirements checklist

| Requirement from the brief | Where |
|---|---|
| Upload 2D drawings: vector CAD exports, multi page PDFs, high resolution images | `pipeline/loaders.py` (PDF, SVG, DXF, PNG, JPG, TIFF), upload in `main.py` and the home page |
| Large drawings without losing small text | Vector text read directly; scans OCR'd in overlapping full resolution tiles plus single cell reads (`pipeline/ocr.py`), ARCHITECTURE.md section 1 |
| Title block: part number, revision, material, scale, units, author, date | `pipeline/titleblock.py`, each field scored separately in `tests/test_accuracy.py` |
| Parts list into queryable records with parent and child rows | `pipeline/bom.py`, `bom_item.parent_id`, `GET /api/bom` filters, Parts page |
| Callouts and tolerances tied to their location | `pipeline/callouts.py`, `callout.bbox` and leader `anchor` |
| Upload Rev A and Rev B and compare | Home page Compare, `POST /api/diffs` |
| Metadata and parts list changes summarised | `pipeline/diff.py` `diff_title_block`, `diff_bom`, `diff_callouts`, `summarize` |
| Added, removed and moved geometry | `pipeline/diff.py` `diff_vector` and `diff_raster`, ARCHITECTURE.md section 3 |
| Pan and zoom canvas, not a static image | OpenSeadragon with DZI tiles, `components/DrawingViewer.tsx` |
| Overlays for parts list items, callouts and diff regions | Document page and diff page, overlay layers toggle |
| Correct AI extracted fields, with an audit trail | Inline edit on the document page, `PATCH` endpoints, `audit_log` table, History tab |
| Hybrid processing: code first, AI only where needed | Vector and DXF parsed natively, OCR for scans, LLM only on small crops when fields are missing (`analyze.refine_with_llm`) |
| Async, checkpointed jobs resilient to throttling | Postgres queue with `SKIP LOCKED`, per step checkpoints in `job_step`, parking on rate limits, retries with backoff (`jobs.py`, `llm.py`) |
| Traceability back to sheet and region | Every title block field, parts list row (plus each cell) and callout stores `sheet` and `bbox`; LLM values store the prompt hash in `source_ref` |
| Public dataset samples or self made Rev B files | `samples/floorplancad/` is a real FloorPlanCAD sheet with a made Rev B; the other pairs are generated |
| Runnable locally: frontend, backend, database, pipeline | `docker compose up --build` |
| Live deployment (optional) | Live demo section above: Vercel web and API projects with Neon Postgres |
| ARCHITECTURE.md: resolution and cropping, coordinate mapping, diffing, limits, scaling | [ARCHITECTURE.md](ARCHITECTURE.md) sections 1 to 5 |
| Sample test pack with an automated accuracy check | `samples/`, `tests/test_accuracy.py`, run in CI |
