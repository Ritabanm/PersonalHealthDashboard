# Personal Health Dashboard (100% Private · Gemma 4 On-Device)

A privacy-first personal Apple Health dashboard where **zero data is ever uploaded to or stored on any server**. Drop your Apple Health `export.zip` (straight from iPhone) or `export.xml` to get interactive charts, yearly breakdowns, Excel-ready CSV exports, and an on-device **Gemma 4** AI chat.

## Highlights

- **100% Browser-Local & Zero Server Storage:**
  - Streams and decompresses `export.zip` (or `export.xml`, 500 MB–2 GB+) directly inside a browser Web Worker (`web/parser.worker.js`) using native `DecompressionStream("deflate-raw")`.
  - Stores only compact daily summaries and workouts in your browser's `IndexedDB` (~300 KB).
  - Add a new `export.zip` each year — new dates merge cleanly without duplicates.
- **On-Device AI Chat (3 Modes):**
  1. **Gemma 4 E2B · Browser WebGPU** (`web/gemma.worker.js`) — Runs `onnx-community/gemma-4-E2B-it-ONNX` (`q4f16`) directly on your GPU via `@huggingface/transformers` v4. Weights cache once in your browser; zero health data ever leaves your device.
  2. **Gemma 4 · Local Ollama** — Connects to local `http://localhost:11434` (`gemma4`) for native Apple Silicon / GPU speed.
  3. **Instant Analytics Engine** — Zero-download built-in Q&A for immediate yearly breakdowns, comparisons, workout vs. rest days, and top records.
- **Interactive Charts & Analytics:**
  - Metric Explorer (23 metrics, Day + 7-day rolling avg / Week / Month views)
  - Sleep Architecture (Deep, Core, REM stages with merged overlapping intervals & wake-date attribution)
  - Heart & Recovery (Resting HR vs. HRV)
  - Workouts Over Time, Day-of-Week Rhythm, Workout Days vs. Rest Days, Activity Rings Heatmap, and Year-over-Year Breakdown
  - Apple Watch vs. iPhone source deduplication to prevent double-counted steps
- **Excel-Ready CSV Exports (<100 MB):**
  - Download `health_daily_summary.csv` and `health_workouts.csv` directly from the browser, or use the optional Python CLI (`convert_export.py`) to also generate a `<100 MB` compact raw records CSV.

## Quick Start (Zero-Server Static Web App)

Serve the repo locally (or use the live GitHub Pages site at **https://ritabanm.github.io/PersonalHealthDashboard/**):

```bash
python3 -m http.server 8766 --bind 127.0.0.1
```

Then open **http://127.0.0.1:8766** and drag & drop your Apple Health `export.zip` or `export.xml`.

### Using Local Ollama with Gemma 4 (Optional)

```bash
ollama pull gemma4
OLLAMA_ORIGINS="*" ollama serve
```

Then select **Gemma 4 · Local Ollama** in the chat dropdown.

## Optional Python CLI & Local FastAPI Dashboard

If you also want a `<100 MB` compact raw records CSV or local SQLite database:

```bash
# Convert export.xml to <100 MB CSVs + SQLite DB
python3 convert_export.py export.xml

# Or launch the optional local FastAPI dashboard (http://127.0.0.1:8765)
./start_dashboard.sh
```

## Project Structure

- `index.html` — Zero-server static dashboard UI
- `parser.worker.js` — Streaming `export.zip` / `export.xml` Web Worker
- `gemma.worker.js` — On-device Gemma 4 E2B WebGPU Web Worker
- `db.js` — Browser `IndexedDB` persistence, analytics, CSV export, and instant Q&A engine
- `convert_export.py` — Optional fast Python streaming XML → `<100 MB` CSV & SQLite converter
- `dashboard.py` & `static/index.html` — Optional local FastAPI server version
- `.github/workflows/pages.yml` — Automatic GitHub Pages deployment for `web/`
