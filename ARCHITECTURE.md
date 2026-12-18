# Architecture

This document explains how the analyzer turns a drawing file into structured data, how it compares two
revisions, and where it falls short. The code is small enough to read alongside this: most of the logic
lives in `backend/app/pipeline/`.

```
upload ─► documents table ─► job queue (Postgres) ─► worker
                                                     │
              load ─► render + tiles ─► per sheet: text ─► tables ─► title block / parts list / callouts
                                                     │                          │
                                                     │             low confidence crop ─► LLM (optional)
                                                     ▼
                                        rows in Postgres with sheet + bbox on every value
                                                     │
         Next.js viewer (OpenSeadragon) ◄─ FastAPI ◄─┘──► diff job ─► diff result + plain English summary
```

Services: `api` (FastAPI), `worker` (same image, runs `python -m app.worker`), `db` (Postgres 16) and
`web` (Next.js). Files, renders and tiles live on a shared volume mounted at `/data`.

## 1. Resolution, cropping and vector parsing

The main rule is: if the file has real text and geometry, use it and never OCR it.

**Vector PDF and SVG.** PyMuPDF gives every text span with its font size and exact box, plus every line,
arc and curve as drawing commands. That is lossless at any sheet size, so a 1.5 mm note on an A0 sheet is
read exactly like the title on an A4. SVG files are opened through the same library, so FloorPlanCAD style
SVGs go down the same path. Circles are recovered from the Bézier curves (four quarter arcs with a shared
centre) because balloons and holes are drawn that way.

**DXF.** ezdxf reads the native entities: `TEXT`, `MTEXT`, `LINE`, `LWPOLYLINE`, `CIRCLE`, `ARC` and
`INSERT` blocks (attributes read, block contents walked so text inside a title block block is found). DXF has
no page, so the loader takes the model space extents, converts units to mm, flips the y axis to match PDF,
and draws a matching PDF for the viewer. Text is redrawn with
DejaVu Sans because the built in PDF fonts have no Ø or ± glyph.

**Raster (PNG, JPG, TIFF, scanned PDF pages).** This is where resolution matters.

* The sheet is never downscaled before OCR. Large images are cut into 1280 px tiles with 192 px overlap and
  each tile goes through RapidOCR (PaddleOCR models on onnxruntime). The overlap is wider than the tallest
  text line at 200 dpi, so a word cut by one tile edge is whole in the next tile. The same word read twice
  in an overlap is deduplicated by box overlap, keeping the longer read.
* A second pass runs on the image rotated 90°, keeping only boxes that are taller than wide in the original.
  That catches vertical dimension text, which detectors miss when it is upright.
* Tables are found from the ruling lines, not from text: a morphological line mask finds horizontal and
  vertical strokes, closed cells are the enclosed regions, and touching cells are grouped into a table.
* Detectors drop single characters ("A" in a revision box, "4" in a qty column). After words are assigned to
  cells, any cell in the title block or parts list that is still empty is cropped with a little padding and
  sent straight to the recogniser, skipping detection. This fixed most of the missing revision and qty values.
* PDF pages with fewer than three text spans are treated as scans and rendered at `RENDER_DPI` (200 by
  default). 200 dpi keeps 1.5 mm text about 12 px tall, which the recogniser reads reliably, while an A0 page
  stays around 62 MP.

**Cropping for the LLM.** The model never sees a whole sheet. When part number or revision is missing, or a
parts list row has no qty or part number, the pipeline crops that table from the full resolution render and
sends the crop with a strict JSON prompt. If no ruled title block was found at all on a scan, it crops the
bottom right corner where title blocks normally sit. Crops are small, so they fit free tier limits. The answer
only fills fields that are still empty; it never overwrites a value read from the file, and filled values are
marked `method = llm` with a lower confidence. Every call is logged with the prompt hash, provider, latency and response, and answers are
cached on disk by a hash of prompt and image, so a rerun or a test run never pays twice.

## 2. Spatial coordinate mapping

Every extracted value carries `sheet` and `bbox` in **sheet units**, with the origin top left and y pointing
down:

| Source | Sheet unit | `mm_per_unit` | `render_scale` (image px per unit) |
|---|---|---|---|
| PDF, SVG | point (1/72 in) | 0.3528 | RENDER_DPI / 72 |
| DXF | point, after converting the file's `$INSUNITS` to mm (1:1 plot) | 0.3528 | RENDER_DPI / 72 |
| Raster | pixel | 25.4 / dpi (from the file, 200 if missing) | 1 |

Three conversions cover everything:

* **To millimetres** (`unit × mm_per_unit`): used by every threshold in the pipeline so the same rule works on
  a 200 dpi scan and a vector PDF. Row tolerance in tables is 2 mm, callout matching radius is 12 mm, the
  geometry tolerance is 0.25 mm. Nothing is hard coded in pixels.
* **To image pixels** (`unit × render_scale`): used to crop for OCR and the LLM, and by the viewer.
* **To the viewer**: the sheet image is cut into a Deep Zoom (DZI) pyramid of 254 px tiles. OpenSeadragon
  works in image pixels, so the frontend multiplies each bbox by `render_scale` and calls
  `imageToViewportRectangle`. Overlays are plain DOM elements pinned to those rectangles, so they stay locked
  to the drawing at every zoom level.

Callouts also get an **anchor**: if a leader line starts at the text box, its other end is stored, so a
dimension points at the feature it describes and not only at where the text was printed. Parts list rows are
linked to balloons (circles of 2.5 to 7 mm holding an item number) so clicking item 3 in the table can also
light up the balloon on the view.

When a reviewer corrects a value, the bbox and the original extracted value stay as they were. Only `value`
changes, `corrected` is set, and the change is written to `audit_log` with user, time, old and new value and
an optional reason.

## 3. Revision diffing

A diff has two independent halves, because "what the drawing says" and "what the drawing shows" fail in
different ways.

**Metadata and parts list.** Each revision is first turned into structured rows (corrections included, so
the diff uses the reviewed values). Then:

* Title block: compared field by field after normalising case, whitespace and OCR noise like stray colons.
* Parts list rows are matched in order of confidence: exact part number, then fuzzy part number (ratio ≥ 88,
  which absorbs a single OCR slip), then item number, then description (≥ 85). Matching on part number first
  means a renumbered list is reported as "2 items renumbered" instead of every row changing. Unmatched rows
  are added or removed.
* Callouts are matched by kind and position in millimetres (within 12 mm after correcting for any shift
  between sheets, an identical text gets a big bonus), and notes by their note number. A matched pair whose
  text differs is explained: "hole count 4 to 6", "tolerance ±0.1 to ±0.05".
* On scans, a part number that differs only in punctuation is ignored, since a speck read as a dot is not an
  engineering change.

The summary is generated from those results in plain sentences: "Item 2 (ISO4017-M6x20): qty 4 to 6.",
"Material changed from AL 6061-T6 to SS 304.", "Geometry: 3 changed areas (2 added, 1 moved)."

**Geometry, vector path.** Revisions are often shifted on the sheet, so the first step is alignment: every
pair of circles with the same radius votes for a translation and the most common one wins (no circles means
no shift is assumed).
Then primitives from both sides go into KD trees and each one looks for a match within 0.25 mm. Unmatched
primitives are clustered (DBSCAN style, 4 mm reach) into regions. A removed region and an added region with
the same shape and size are paired into a **moved** region; overlapping removed and added regions become
**changed**. Only lines, arcs and circles take part; text is left to the
other half of the diff, and the title block and parts list areas are masked so a changed qty cell border
does not show up as geometry.

**Geometry, raster path.** Both images are put on white (FloorPlanCAD PNGs have a transparent background) and resampled to 6 px per mm, aligned with ORB features and a
partial affine fit (rotation, scale, shift: enough for a rescanned sheet), and binarised. The ink difference
is computed with a 5 × 5 dilation tolerance so antialiasing and half pixel drift don't count. Table areas are
masked, connected components under 4 mm² of ink are dropped, and the rest are grouped into regions and labelled
added, removed or moved the same way.

Each region is stored with its box in millimetres and in each side's sheet units, so the diff page can draw
it on both viewers and zoom both to the same spot.

## 4. Limits on dense blueprints

These are the places I know it breaks or gets weak, from testing on the samples and from how the methods work.

* **Overlapping text and linework on scans.** Hatching, centre lines or a leader through a number make the
  detector split or merge words. The vector path doesn't have this problem; the raster path does, and the
  Ø80 tolerance callout on the flange scan is the one callout the accuracy test still misses because a
  leader runs through it.
* **Symbols.** Ø is often read as 0 or O, and GD&T frame symbols are mostly lost by OCR. There is a fix up
  rule for Ø in front of a number, and GD&T frames are recognised in vector files from their symbol glyphs,
  but GD&T on scans needs a dedicated symbol classifier.
* **Tables without ruling lines.** Table detection depends on drawn cell borders. A parts list laid out with
  whitespace only will not be found as a table; its text still comes through as loose words, and that is the
  case the LLM fallback is there for.
* **Dense geometry diffs.** On a busy floor plan a small change sits next to many unrelated primitives, so
  the clustering can merge nearby edits into one region or a moved door can show as removed plus added if
  its shape changed too. Regions are honest about location but not always about type.
* **Large rasters.** An A0 at 400 dpi is about 250 MP. Tiling keeps OCR memory flat, but the raster diff
  works on a resampled copy (6 px/mm), so changes smaller than about half a millimetre are not seen. Thin grey
  furniture strokes are near that limit; at 4 px/mm a moved armchair on the FloorPlanCAD sheet was missed.
* **Multi sheet assemblies.** Fields are merged across sheets with the first sheet winning. A drawing whose
  parts list continues over two sheets works; one where sheets disagree on a field only reports the first.
* **No 3D.** DeepCAD and ABC are 3D model datasets. This project stays 2D, as agreed; a 3D diff would need
  mesh or B-rep comparison and is out of scope.
* **LLM output.** The model is only asked about small crops and its answers are validated, but a confident
  wrong read of a crop is still possible. That is why every LLM filled value is marked by method in the UI
  and can be corrected.

## 5. How this scales

Today it runs as four containers on one machine, which is fine for a team uploading drawings by hand. The
parts that would need to change, in the order I'd do them:

1. **More workers.** The queue is a Postgres table claimed with `FOR UPDATE SKIP LOCKED`, so workers can be
   added with `docker compose up --scale worker=N` or as replicas in Kubernetes with no coordination. Each
   step of a job is checkpointed (`job_step`), so a crashed or redeployed worker resumes at the last finished
   sheet instead of starting over, and jobs stuck in `running` for 15 minutes are picked up again.
2. **Parallel sheets.** The checkpoints are already per sheet. Splitting `prepare:i` and `extract:i` into
   their own jobs would let a 40 sheet set run on 40 workers.
3. **Object storage.** Uploads, renders and tiles are on a shared volume now. Moving them to S3 or Azure
   Blob (same paths as keys) and serving tiles through a CDN removes the shared disk, which is the only
   thing tying api and workers to one host.
4. **LLM quota.** The gateway tracks requests per minute and per day per provider, falls through Gemini,
   Groq and OpenRouter in order, opens a circuit after three failures, and when every provider is rate
   limited the job is **parked** with a `run_after` time instead of failing. With a shared Redis bucket
   instead of an in process one, many workers could share one quota correctly.
5. **Search.** Parts list search uses indexed columns and `ILIKE`. At hundreds of thousands of rows a
   trigram index (`pg_trgm`) on part number and description is the next step, before anything like
   Elasticsearch.
6. **Batch imports.** For a dataset like FloorPlanCAD, a small script can enqueue thousands of files
   directly; the API is not on the hot path for processing.

The hosted demo on Vercel shows the other end of this: no long running processes at all. The API is one
serverless function, files sit in a Postgres table behind the same paths (`filestore.py`, a stand in for
step 3), and the status calls the UI makes while polling each run one queued job (`INLINE_JOBS`). Because
steps are checkpointed, a call that times out just leaves the job for the next one. It is slower per job
than a real worker, but it proves the queue does not depend on any one process staying alive.

What I would not do yet: a separate message broker. Postgres as the queue keeps job state, documents and
results in one transaction, and it is far from its limits at this scale.
