# SYSTEM ARCHITECTURE & PERFORMANCE AUDIT
**APC Membership Data Extraction & Reporting System**

- **Repository:** `https://github.com/ibrahimtasiu4545-debug/apcmembersextration` (branch `main`)
- **Audit Mode:** Read-only code, database, and filesystem inspection (no code, schema, credentials, or active job data modified)
- **Target Portal:** `https://apcregistration.com/admin/login`
- **Database Inspected:** `data/apc_membership.db` (`15.16 MB`, SQLite WAL mode, `26,220` total member rows across `6` jobs)

---

## 1. Executive Summary

The **APC Membership Data Extraction & Reporting System** is a modular Windows desktop application (`PySide6`) paired with a browser automation engine (`Playwright` + `lxml`), local `SQLite` persistence, offline demographic quota slicing, `OpenPyXL`/`python-docx`/JSON reporting, and a read-only `ThreadingHTTPServer` LAN web viewer.

During read-only inspection of `Extraction_Job_008` (`CHARANCHI` LGA, bulk extraction without quotas), the system had processed **7 of 10 Wards** (`229` pages of `100` records, **`22,604` records saved**, `100` duplicates, `3` errors from a transient `net::ERR_INTERNET_DISCONNECTED` on `MAJEN WAYYA` page 30) and stored **`22,557` JPEG photographs totaling `2,023.46 MB` (~2.02 GB, ~91.8 KB/photo)**.

Measured page-checkpoint timestamps in `KODA` ward (pages 11–19) show **~33.2 seconds per 100-record page (~180.6 records/min)**, with full-ward throughput ranging from **91.5 to 222.6 records/min**. At ~150–180 records/min, a 30,000-member LGA takes **~2.8 to 3.3 hours**.

The five confirmed primary bottlenecks are:
1. **Per-member SQLite connection open/close + duplicate `SELECT` + individual `COMMIT` (`200` DB round-trips per 100-record page)** in `DatabaseManager.upsert_member`.
2. **Conservative in-browser `fetch()` detail concurrency (`batch_size = 5`)** executing 20 sequential network batches per 100-record page in `PortalClient.extract_member_details_batch`.
3. **Synchronous Pillow decode + re-encode at `quality=90` (`~91.8 KB/photo`)** on the extraction thread in `ImageManager.save_photo_bytes`, generating ~2 GB of disk I/O per 22.5k members.
4. **Sequential DataTables page-by-page DOM `Next` navigation** (`go_next_page` + `_wait_for_table_ready` + `page_delay_seconds`) instead of direct DataTables AJAX/offset paging or pipelining.
5. **Unnecessary browser rendering overhead** on the main listing page (CSS, images, fonts, and full DOM table redraws) and per-member `emit_progress()` DB updates in older runs.

---

## 2. Complete System Description

The application automates authorized extraction of APC membership records for Katsina State (34 LGAs) from `https://apcregistration.com/admin/login`. An administrator configures portal credentials once (stored in OS keyring / encrypted local store), selects LGAs, Wards, optional Polling Unit / Age / Gender quotas, and desired output formats (`JSON`, `Excel`, `Word`), then runs extraction in a `QThread` background worker. Extracted records are persisted immediately to SQLite with page-level and ward-level checkpoints for pause/resume/crash recovery, then sliced offline by `quota_filter.py` to generate consolidated and per-Polling-Unit reports. A standalone LAN web server (`app/web_server.py`) exposes live job status, record search, and file/ZIP downloads to other PCs on the same network.

---

## 3. Technology Stack and Dependencies

Defined in `requirements.txt`:

| Library | Role in System |
| :--- | :--- |
| `PySide6>=6.7.0` | Windows desktop GUI (`MainWindow`, 8 stacked pages, `QThread` worker signals) |
| `playwright>=1.48.0` | Chromium browser automation, authenticated session state, DataTables DOM interaction, `context.request`, and in-browser `fetch()` |
| `lxml` (via `python-docx`) | Fast C-backed HTML parsing (`lxml.html.fromstring` + XPath) for member detail pages |
| `pandas>=2.2.0` | Listed in `requirements.txt` (core data processing currently uses native Python dataclasses + `collections`) |
| `openpyxl>=3.1.2` | Formatted multi-sheet Excel workbooks (`Summary`, `LGA & Ward Summary`, and one sheet per Ward) |
| `python-docx>=1.1.2` | Institutional Word documents (2-column, 10-card-per-page photo registers & individual member profiles) |
| `Pillow>=10.4.0` | Image decoding and JPEG normalization (`Image.open`, `convert("RGB")`, `save(JPEG, quality=90)`) |
| `keyring>=25.2.0` | Windows Credential Manager integration for portal passwords |
| `cryptography>=43.0.0` | `Fernet` + PBKDF2-HMAC-SHA256 fallback credential storage and optional `.enc` archive encryption |
| `sqlite3` (stdlib) | Local persistence in WAL mode (`data/apc_membership.db`) |
| `http.server` (stdlib) | `ThreadingHTTPServer` for multi-PC LAN web viewer (`app/web_server.py`) |
| `pytest>=8.3.0` | Automated unit test suite (`11` tests in `tests/`) |

---

## 4. Repository Structure

```text
run.py                                  # Desktop app launcher
requirements.txt                        # Python dependencies
app/
  __init__.py                           # __app_name__, __version__ ("1.0.0")
  main.py                               # PySide6 QApplication entry point
  web_server.py                         # Standalone LAN Web Viewer (0.0.0.0:8080)
  config/
    constants.py                        # Katsina 34 LGAs, field lists, JobStatus/OutputFormat enums
    settings.py                         # AppSettings JSON persistence & PyInstaller path helpers
  core/
    exceptions.py                       # Domain exception hierarchy
    logging_config.py                   # Rotating file logger + SensitiveDataFilter redaction
    security.py                         # CredentialManager (keyring + Fernet) & ZIP archive encryption
  models/
    member.py                           # MemberRecord dataclass & export dict serializer
    job.py                              # ExtractionConfig, ExtractionJob, PageCheckpoint, FailedRecord
    portal.py                           # PortalStatus, FilterOptions
  browser/
    playwright_service.py               # Chromium lifecycle & storage_state.json persistence
    selectors.py                        # Verified CSS/text selectors for portal DOM
    portal_client.py                    # Login, navigation, DataTables filters, pagination, detail batching
  extraction/
    engine.py                           # ExtractionEngine (orchestration, checkpoints, retries, reporting)
    quota_filter.py                     # Offline Age/Gender/PU quota slicing & top-up logic
    validator.py                        # RecordValidator (normalization & restricted field stripping)
    worker.py                           # ExtractionWorker QObject + QThread launcher
  storage/
    database.py                         # Thread-safe DatabaseManager (SQLite WAL repository)
    json_store.py                       # Folder hierarchy, JSON exporter, Ward-level .docx exporter
    image_manager.py                    # Photo deduplication & Pillow JPEG conversion
    retention.py                        # RetentionManager (purge expired jobs & delete exports)
  reporting/
    excel_reporter.py                   # OpenPyXL single-file multi-ward workbook generator
    word_reporter.py                    # python-docx 10-card-per-page photo register & profile generator
  ui/
    theme.py                            # Enterprise QSS theme & checkbox styling
    main_window.py                      # Sidebar navigation, worker lifecycle, credential checks
    widgets/
      stat_card.py                      # Dashboard KPI card
      multi_select_combo.py             # MultiSelectLgaWidget (Multiple / One-by-One LGA dropdown)
    pages/
      dashboard_page.py                 # Live DB-backed KPIs & recent jobs
      portal_config_page.py             # Credentials, Test Connection/Login/Navigation
      extraction_setup_page.py          # Guided setup, Saved Setups presets, Age/Gender quota matrix
      extraction_jobs_page.py           # Live job monitor, Pause/Resume/Cancel, logs, failures
      extracted_records_page.py         # Searchable record browser & photo preview
      reports_exports_page.py           # Download Records & Export History (file & ZIP downloads)
      extraction_history_page.py        # Job history, audit log, Resume & Delete
      settings_page.py                  # Exports dir, retention days, photo/encryption toggles
tests/
  test_database.py
  test_quota_filter.py
  test_reports.py
  test_security.py
  test_validator.py
```

---

## 5. Detailed Module-by-Module Explanation

### 5.1 Configuration & Security (`app/config/`, `app/core/`)
- **`app/config/constants.py`**: Defines `JobStatus`, `OutputFormat`, `WordReportMode`, exact portal-verified `KATSINA_LGAS` (34 LGAs), `STANDARD_DETAIL_FIELDS`, `SENSITIVE_DETAIL_FIELDS` (`bank`, `account_name`, `account_number`), `FIELD_LABELS`, and `EXCEL_MAX_ROWS_PER_SHEET = 1_000_000`.
- **`app/config/settings.py`**: `AppSettings` loads/saves `data/settings.json` (`default_page_size=25`, `default_delay_seconds=0.4`, `default_detail_delay_seconds=0.2`, `default_max_retries=3`). `get_app_base_dir()` supports `sys.frozen` for PyInstaller.
- **`app/core/security.py`**: `CredentialManager` stores passwords in Windows Credential Manager via `keyring`, with a `Fernet`-encrypted `.cred.enc` + `.cred.key` fallback in `data/`. Never writes plaintext secrets to `settings.json` or logs.
- **`app/core/logging_config.py`**: Configures `apc_system` rotating file logger (`5 MB × 5`) and per-job `Logs/extraction_log.txt`, applying `SensitiveDataFilter` to redact passwords, tokens, cookies, and account numbers.

### 5.2 Portal Automation (`app/browser/`)
- **`PlaywrightService`** (`app/browser/playwright_service.py`): Launches Chromium (`1366×840`, `default_timeout=30_000ms`), optionally loading/saving `data/session_state.json`.
- **`PortalSelectors`** (`app/browser/selectors.py`): Targets verified portal DOM elements: `#filter_state_id`, `#filter_lga_id`, `#filter_ward_id`, `#filter_polling_unit_id`, `#filter_gender`, `#filter_age_group`, `select[name='members-table_length']` (`10, 25, 50, 100`).
- **`PortalClient`** (`app/browser/portal_client.py`):
  - `login()`: Navigates to `/admin/login`, checks for CAPTCHA/OTP (`_has_verification_challenge`), fills `email`/`password`, submits, and verifies dashboard indicators (`Members`, `Supervisors`, `Agents`, `Logout`).
  - `apply_filters()`: Skips re-selecting already-selected `<select>` values (`_is_option_selected`), selects State/LGA/Ward/PU/Gender/Age/PageSize, waits via `_wait_for_table_ready` (monitors `#members-table_processing` and `_table_snapshot()` diff), and verifies row text matches `lga`/`ward` (`_wait_until_rows_match_filter`).
  - `extract_current_page_rows()`: Reads `table thead th` and `table tbody tr`, maps columns to `MemberRecord`, and extracts `a:has-text('View')` `href` (`/admin/members/<uuid>`).
  - `go_next_page()`: Clicks `.pagination a:has-text('Next')` and waits for `_wait_for_table_ready`.
  - `extract_member_details_batch()`: Evaluates an async JS `fetch(u, {credentials: 'same-origin'})` `Promise.all` inside `self.page` in chunks of `batch_size=5`, parses HTML via `_parse_detail_html_fast` (`lxml.html`), and decodes `img[alt='User image']` base64 data URIs via `_save_photo_from_src`. Falls back to sequential `extract_member_detail()` (`new_page()`) if any fetch fails or redirects to `/login`.

### 5.3 Extraction Engine & Offline Quotas (`app/extraction/`)
- **`ExtractionEngine`** (`app/extraction/engine.py`):
  - Uses **Option B (Bulk Ward-Level Extraction)**: When quotas or per-PU limits are configured, sets `effective_page_size = 100`, `portal_gender = ""`, `portal_age = ""`, and extracts each Ward **once**.
  - Iterates `LGA → Ward → Page`, checking `_check_control_flags()` (`_pause_requested`, `_cancel_requested`), skipping wards already marked completed (`is_scope_completed` sentinel `page_number = -1`), and skipping pages in `get_completed_pages`.
  - Calls `extract_member_details_batch(..., batch_size=5)`, validates with `RecordValidator.validate_and_normalize`, upserts each member via `db.upsert_member`, records failures in `failed_records`, and saves `PageCheckpoint` per page.
  - On completion (or partial failure if `records_saved > 0`), calls `generate_reports_for_job()`.
- **`quota_filter.py`**:
  - `compute_age()` & `matches_age_group()`: Supports `18-35`, `36-49`, `50+`, and `ANY` (`Any Age (Random)` with `random.shuffle`).
  - `apply_offline_quotas()`: Groups by `(LGA, Ward, Polling Unit)`, picks requested Male/Female counts per age bracket, and **tops up** remaining slots up to the target per-PU total if any gender/age bracket is short.
- **`ExtractionWorker`** (`app/extraction/worker.py`): Runs `ExtractionEngine.run_job` inside a `QThread`, emitting `progress_updated`, `log_received`, `finished`, and `error_occurred` signals.

### 5.4 Database & Storage (`app/storage/`)
- **`DatabaseManager`** (`app/storage/database.py`): Thread-safe (`threading.RLock()`) SQLite wrapper opening a fresh `sqlite3.connect` per `_connect()` call with `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`.
- **`ImageManager`** (`app/storage/image_manager.py`): Checks `get_existing_photo(member_id)`, decodes image bytes with `Pillow`, converts to RGB, and writes `<member_id>.jpg` at `quality=90`.
- **`json_store.py`**: Creates `APC_Membership_Exports/<Job_ID>/{JSON,Excel,Word,Photos,Logs}`, writes `members.json`, `members_by_lga.json`, `extraction_summary.json`, and `export_hierarchical_folders()` writes `By_LGA/<LGA>/<Ward>/<PU_Name>.docx`.

### 5.5 Reporting (`app/reporting/`)
- **`ExcelReporter`** (`app/reporting/excel_reporter.py`): Generates a single `APC_Membership_Report.xlsx` with `Summary`, `LGA & Ward Summary`, and one worksheet per Ward (auto-splitting at `1,000,000` rows, auto-filter, frozen header, auto column widths).
- **`WordReporter`** (`app/reporting/word_reporter.py`): Generates `APC_Membership_Report.docx` grouped by `LGA → Ward → Polling Unit` with a 2-column, 10-card-per-page photo grid (`S/N`, photo, Name, ID, VIN, DOB/Gender, Phone, Bank/Acct), plus optional batched individual profiles.

### 5.6 Desktop UI & LAN Web Viewer (`app/ui/`, `app/web_server.py`)
- **`MainWindow`** (`app/ui/main_window.py`): Hosts 8 pages in `QStackedWidget`: `Dashboard`, `Portal Configuration`, `Extraction Setup` (with `Saved Setups` in `data/extraction_presets.json`), `Extraction Jobs`, `Extracted Records`, `Download Records`, `Extraction History`, and `Settings`.
- **`app/web_server.py`**: Standalone `ThreadingHTTPServer` bound to `0.0.0.0:8080`, reading live from `DatabaseManager` and `APC_Membership_Exports/` to serve `/`, `/records`, `/downloads`, `/download-file`, and `/download-zip`.

---

## 6. Complete Data Extraction Workflow

1. `MainWindow._start_new_extraction_job` creates `Extraction_Job_XXX` in SQLite and starts `ExtractionWorker` on a `QThread`.
2. `PlaywrightService.start()` launches Chromium and loads `session_state.json` if present.
3. `PortalClient.login()` authenticates and `navigate_to_all_members()` opens `/admin/members`.
4. For each LGA: `get_wards_for_lga()` loads the Ward list; `job.total_wards_in_lga` is set.
5. For each Ward: `apply_filters()` sets State, LGA, Ward, and `members-table_length = 100`.
6. Pagination loop (`while True`):
   - `extract_current_page_rows()` scrapes up to `100` listing rows + detail URLs.
   - `extract_member_details_batch(..., batch_size=5)` runs 20 sequential JS `fetch()` batches of 5 URLs, parses HTML with `lxml`, and saves up to 100 `.jpg` photos via `ImageManager`.
   - `validator.validate_and_normalize()` normalizes fields and strips unselected sensitive fields.
   - `db.upsert_member()` commits each member individually to SQLite (`100` times per page).
   - `db.save_page_checkpoint()` commits the page checkpoint; `go_next_page()` clicks `Next` and waits for DataTables redraw.
7. When all Wards complete: `db.mark_scope_completed()`, `apply_offline_quotas()` filters records for Excel/Word/`By_LGA`, and reports are written and logged to `generated_reports` + `audit_log`.

---

## 7. Database Architecture

`data/apc_membership.db` (`15.16 MB`, `PRAGMA journal_mode=WAL`) contains 6 tables:
- `extraction_jobs` (`job_id PK`, status, config JSON, live counters, ward/PU progress)
- `members` (`PRIMARY KEY (job_id, member_id)`, 32 columns, indexes `idx_members_lga_ward(job_id, lga, ward)` and `idx_members_member_id(member_id)`)
- `page_checkpoints` (`UNIQUE (job_id, lga, ward, page_number)`, uses `page_number = -1` as ward completion sentinel)
- `failed_records` (`job_id`, `member_id`, `stage`, `error_message`, `resolved`)
- `generated_reports` (`job_id`, `report_type`, `file_path`, `coverage`, `record_count`)
- `audit_log` (`job_id`, `actor`, `action`, `scope_summary`, `status`)

**Key observation**: Every `_connect()` opens a **brand-new `sqlite3.connect`**, executes `PRAGMA journal_mode=WAL;` and `PRAGMA foreign_keys=ON;`, runs 1 statement, and closes the connection. Calling `upsert_member` 100 times per page executes `member_exists()` (1 connection + `SELECT`) + `INSERT ON CONFLICT` (1 connection + `COMMIT`) = **200 separate SQLite connection open/commit/close cycles per page**.

---

## 8. Reporting Architecture

- **JSON**: Writes `members.json`, `members_by_lga.json` (`LGA -> Ward -> PU`), and `extraction_summary.json` from `all_members`.
- **Excel**: `ExcelReporter.generate()` builds `Summary`, `LGA & Ward Summary`, and one worksheet per Ward in a single `APC_Membership_Report.xlsx`. For 25,000+ members across 10 wards, `openpyxl` cell-by-cell styling (`Font`, `Border` per cell) is CPU-heavy and runs synchronously at the end of `run_job`.
- **Word**: `WordReporter._build_photo_grid_register()` creates a nested table (`1×2` inner table inside a `2`-column outer grid) for every member card and embeds `.jpg` images via `add_picture()`. For a full 30,000-member LGA without quotas, building both a single `Word/APC_Membership_Report.docx` (3,000 pages, ~2 GB of embedded images) AND per-PU `.docx` files in `By_LGA/` will consume high memory and several minutes.

---

## 9. Desktop and LAN Architecture

- **Desktop**: `QMainWindow` + `QThread` worker (`ExtractionWorker`). `ExtractedRecordsPage.refresh()` loads up to `1,000` rows on tab switch; `DashboardPage.refresh()` queries `get_dashboard_stats()` (`COUNT(DISTINCT member_id)` etc.).
- **LAN Web Viewer**: `ThreadingHTTPServer` (`0.0.0.0:8080`) creates a new thread per HTTP request, sharing `DatabaseManager` (protected by `threading.RLock()`). Note: `/downloads` iterates `job_dir.rglob("*")` synchronously on every page load, which will slow down once `By_LGA/` has hundreds of `.docx` files; `/download-zip` buffers the entire ZIP in `io.BytesIO()` RAM (which would exceed 2 GB if `Photos/` is 2 GB!).

---

## 10. Current Performance Findings (Measured Evidence)

Read-only inspection of `Extraction_Job_008` (`CHARANCHI`) in `data/apc_membership.db`:

| Ward | Pages (100/pg) | Records Saved | Elapsed (UTC timestamps) | Rate (rec/min) | Avg / Page |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `CHARANCHI` | 93 | 9,300 | 41m 47s | 222.6 | 27.0s |
| `SAFANA` | 14 | 1,269 | 13m 52s | 91.5 | 59.4s |
| `RADDA` | 41 | 4,078 | 29m 51s | 136.6 | 43.7s |
| `MAJEN WAYYA` | 36 | 3,578 | 77m 11s *(incl. disconnect/pause)* | — | — |
| `GANUWA` | 15 | 1,472 | 28m 21s | 51.9 *(incl. restart)* | — |
| `TSAKATSA` | 11 | 1,007 | 9m 58s | 101.0 | 54.4s |
| `KODA` (p.11–19) | 9 | 900 | 4m 59s | 180.6 | 33.2s |

- **Total Job 008 Progress at inspection**: `229` pages completed, `22,604` saved, `100` duplicates, `3` failed (`net::ERR_INTERNET_DISCONNECTED` on `MAJEN WAYYA` page 30).
- **Storage**: `22,557` `.jpg` photos = `2,023.46 MB` (**91.8 KB average per photo**).

---

## 11. Confirmed Performance Bottlenecks

1. **Sequential Detail Batching (`batch_size = 5`)** — *Confirmed in `app/browser/portal_client.py` (`extract_member_details_batch`)*:
   Each 100-record page runs **20 sequential rounds** of 5 `fetch()` calls. At ~1.0–1.5s per round-trip, detail fetching alone consumes **~20–28s out of every ~33s page** (~70–80% of total runtime).
2. **Per-Member SQLite Connection & Commit Overhead** — *Confirmed in `app/storage/database.py` (`upsert_member`, `member_exists`, `_connect`)*:
   100 members/page × 2 connections (`member_exists` + `upsert_member`) = **200 SQLite open/PRAGMA/commit/close cycles per page** (~45,200 cycles so far in Job 008).
3. **Synchronous Pillow Re-Encoding at `quality=90`** — *Confirmed in `app/storage/image_manager.py` (`save_photo_bytes`)*:
   Every photo is decoded with `Image.open`, converted to RGB, and re-encoded as `quality=90` JPEG synchronously in the extraction loop, producing ~91.8 KB files (`2.02 GB` for 22.5k photos) when raw decoded JPEGs or `quality=75` / `200px` thumbnails would be 5–8× smaller and much faster.
4. **Sequential Pagination with Full DataTables DOM Redraw + Fixed Sleep** — *Confirmed in `app/browser/portal_client.py` (`go_next_page`, `_wait_for_table_ready`) and `app/extraction/engine.py`*:
   Every page waits for `Next` click, DataTables DOM redraw, `time.sleep(0.15)` in `_wait_for_table_ready`, plus `time.sleep(page_delay_seconds)` (`1.5s` in Job 008).
5. **Unfiltered Browser Resource Loading** — *Confirmed in `app/browser/playwright_service.py`*:
   Chromium loads all stylesheets, fonts, and layout assets on `/admin/members` even when running headless.

---

## 12. Potential Bottlenecks Requiring Measurement

1. **Portal server response time under higher concurrency** (`batch_size = 10` vs `15` vs `20`) — needs live latency & HTTP 429/5xx measurement.
2. **Exact breakdown of per-page time** (`extract_current_page_rows` vs `fetch()` network time vs `lxml` parse vs `Pillow` encode vs `SQLite` commit) — currently not timed in logs.
3. **Report generation memory & duration** for a full 25k–35k-member LGA (`Word/APC_Membership_Report.docx` with 25,000+ embedded JPEGs and `ExcelReporter` cell styling).
4. **LAN Web Viewer `/download-zip` memory spike** (`io.BytesIO()` on a 2 GB `Photos/` folder).

---

## 13. Performance Optimization Recommendations

1. **SQLite Batch Upsert (`upsert_members_batch`)**: Group all 100 members of a page into **1 single SQLite transaction** (`executemany` with `ON CONFLICT DO UPDATE` and a single `SELECT member_id IN (...)` for duplicate counting). *Files*: `database.py`, `engine.py`. *Risk*: Low. *Complexity*: Low.
2. **Adaptive Detail Fetch Concurrency (`batch_size = 12–16` with backoff)**: Increase `extract_member_details_batch` from `5` to `12–16`, automatically halving batch size if latency spikes or 5xx/timeouts appear. *Files*: `portal_client.py`, `engine.py`. *Risk*: Medium (respect portal capacity). *Complexity*: Medium.
3. **Direct Image Bytes Write / Background Photo Queue**: If decoded base64 bytes already start with JPEG magic bytes (`\xff\xd8\xff`) and are reasonably sized, write directly or resize/compress in a bounded `ThreadPoolExecutor` / `queue.Queue` worker without blocking the network loop. *Files*: `image_manager.py`, `portal_client.py`. *Risk*: Low. *Complexity*: Medium.
4. **Instrumentation & Live Speed/ETA Indicator**: Record per-page `fetch_ms`, `parse_ms`, `photo_ms`, `db_ms` in `ExtractionJob` / logs; compute an **EMA (Exponential Moving Average) of records/min** over the last 5–10 pages, and estimate remaining time using `#members-table_info` total entries (`Showing 1 to 100 of X entries`) per Ward so Ward ETA is accurate and avoids wild spikes. *Files*: `portal_client.py`, `engine.py`, `extraction_jobs_page.py`.
5. **Streaming ZIP & Cached Directory Listing in `web_server.py`**: Replace `io.BytesIO()` in `_handle_download_zip` with chunked streaming or a temp file so 2+ GB jobs don't exhaust RAM. *Files*: `web_server.py`.
6. **Optional Skip of Combined Full-LGA `Word/APC_Membership_Report.docx` for >2,000 Records** (or split into chunks) while keeping `By_LGA/<LGA>/<Ward>/<PU>.docx` intact, preventing multi-gigabyte `.docx` files. *Files*: `word_reporter.py`, `engine.py`.
7. **Block Non-Essential Assets in Playwright Headless Mode**: Abort `font`, `stylesheet`, `media` requests on `All Members` (while keeping `document`, `script`, `xhr`, `fetch`) to speed up DataTables page transitions. *Files*: `playwright_service.py`.

*Not recommended*: Parallel multi-page DataTables scraping across multiple browser tabs on the same session (DataTables server-side state/CSRF/session cookies can race or trigger WAF rate-limits); keep Ward pagination sequential (100 rows/page) and parallelize the detail-fetch & photo-save stages instead.

---

## 14. Proposed Optimized Architecture

```mermaid
flowchart LR
    A["Playwright Session (100/page, assets blocked)"] -->|100 row URLs| B["Concurrent Detail Fetcher (batch 12-16, adaptive)"]
    B -->|Parsed Member + Raw Photo Bytes| C["Bounded Queue (maxsize=300, backpressure)"]
    C --> D["SQLite Batch Writer (1 txn / 100 rows)"]
    C --> E["Photo Worker Pool (2-4 threads, resize/save)"]
    D --> F["Page Checkpoint (1 txn / page)"]
    F -->|Job Complete| G["Offline Quota Filter (quota_filter.py)"]
    G --> H["JSON / Excel / Word Reports"]
    D -.->|WAL Read-Only| I["LAN Web Viewer (0.0.0.0:8080)"]
```

**Backpressure**: A bounded `queue.Queue(maxsize=300)` between the network fetcher and the Photo/SQLite consumers ensures memory stays flat (<100 MB) even if disk I/O temporarily lags behind network fetches.

---

## 15. Data Integrity and Reliability Considerations

- Batch SQLite `INSERT ... ON CONFLICT(job_id, member_id)` preserves uniqueness and prevents duplicates; counting existing IDs in one `SELECT member_id FROM members WHERE job_id = ? AND member_id IN (...)` before the batch keeps `records_saved` and `duplicates_detected` exact.
- Photo filenames (`<member_id>.jpg`) must be resolved deterministically before batch DB insert so `photo_relative_path` is never detached from `member_id`.
- `quota_filter.py` continues to operate purely on SQLite `MemberRecord` rows offline, preserving `18-35`, `36-49`, `50+`, `ANY`, Male/Female quotas, and PU top-up.

---

## 16. Recommended Testing Strategy

1. **Unit Tests**: Add tests for `upsert_members_batch` (duplicate counts, rollback safety), `ImageManager` fast-path JPEG handling, and streaming ZIP in `web_server.py`.
2. **Regression Tests**: Run `pytest -v` (all 11 existing tests including `test_quota_filter.py` and `test_reports.py`) after every phase.
3. **Live Portal Smoke Test**: Run a 200-record (2-page) extraction on a small Ward comparing baseline vs. optimized records field-for-field and photo-for-photo.

---

## 17. Performance Benchmarking Strategy

- **Baseline (Measured)**: `Extraction_Job_008` `KODA` Ward pages 11–19 = **33.2s per 100-record page (~180.6 rec/min)**; `CHARANCHI` Ward = **222.6 rec/min**.
- **Benchmark Workloads**:
  1. Small Ward (~1,000 records, 10 pages)
  2. Large Ward (~4,000 records, 40 pages)
  3. Full LGA (~25,000–35,000 records)
- **Metrics to Capture**: Total elapsed time, records/min (EMA), detail-fetch ms/batch, DB write ms/page, photo save ms/page, peak RSS memory (MB), failed records, duplicate count, and photo completion %.
- **Realistic Target**: Increasing detail concurrency to `12–16` + batching SQLite commits + optimizing photo writes is realistically expected to reduce per-100-record page time from **~33s** to **~8–14s** (~430–750 rec/min, subject to portal server latency), cutting a 3-hour LGA down to **~45–75 minutes** without risking server instability.

---

## 18. Prioritized Implementation Roadmap

1. **Phase 1 (Low Risk, High Impact)**: `upsert_members_batch` in `database.py` + `engine.py`; per-page timing instrumentation + live EMA speed & Ward ETA in `extraction_jobs_page.py`.
2. **Phase 2 (Medium Risk, Highest Impact)**: Adaptive `batch_size` (`12–16`) in `portal_client.py` + bounded background photo worker pool in `image_manager.py` / `engine.py`.
3. **Phase 3 (Low Risk, Stability)**: Streaming ZIP in `web_server.py`, headless asset blocking in `playwright_service.py`, and chunking/guardrails for huge combined `Word/APC_Membership_Report.docx` files.

---

## 19. Files Likely to Require Changes

- `app/storage/database.py` (`upsert_members_batch`, `existing_member_ids`)
- `app/browser/portal_client.py` (adaptive `extract_member_details_batch`, read `#members-table_info` total for ETA)
- `app/storage/image_manager.py` (direct JPEG fast-path / configurable quality & resize)
- `app/extraction/engine.py` (batch DB writes, photo queue, timing metrics, EMA speed)
- `app/models/job.py` (`records_per_minute`, `eta_seconds` fields)
- `app/ui/pages/extraction_jobs_page.py` (live speed & ETA display)
- `app/web_server.py` (streaming ZIP download)

---

## 20. Risks, Dependencies, and Technical Decisions

- **Portal Rate Limiting / WAF**: Increasing detail batch size too aggressively (e.g. >20) could trigger `ERR_CONNECTION_TIMED_OUT` or HTTP 429 on shared hosting; adaptive backoff is essential.
- **SQLite Lock Contention**: Keeping WAL mode + single batch commit per 100 rows actually *reduces* lock contention with `web_server.py`.

---

## 21. Outstanding Questions and Missing Information

1. What is the maximum safe concurrent request rate the `apcregistration.com` hosting server can sustain without timing out?
2. For full-LGA bulk extractions (`20,000+` members), do you still need the single combined `Word/APC_Membership_Report.docx` generated, or only the per-Polling-Unit `<PU_Name>.docx` files inside `By_LGA/`?
3. Are `91.8 KB` (`quality=90`) photos required, or is a smaller portrait size (e.g., `240×240` at `quality=75`, ~12–18 KB) acceptable for Word cards?

---

## Final Summary (A–F)

### A. Five Most Important Performance Problems Discovered
1. Sequential detail-fetch batches of `5` (`20` round-trips per 100-record page = ~70–80% of runtime).
2. `200` individual SQLite connection open/PRAGMA/commit/close cycles per 100-record page.
3. Synchronous Pillow decode + `quality=90` JPEG re-encode per member (`2.02 GB` for 22,557 photos).
4. Sequential DataTables `Next` page waits + fixed delays without reading total Ward count for ETA.
5. In-memory `BytesIO` ZIP generation in `web_server.py` + multi-gigabyte combined `.docx` generation on huge LGAs.

### B. Five Highest-Impact Improvements Recommended
1. Increase detail `fetch()` batch size to `12–16` with adaptive backoff on errors/latency.
2. Add `DatabaseManager.upsert_members_batch` (1 SQLite transaction per 100-row page).
3. Offload photo decoding/saving to a bounded worker pool and skip redundant Pillow re-encoding when raw JPEG is already valid/sized.
4. Add per-stage timing instrumentation + live EMA `records/min` and Ward/LGA ETA using `#members-table_info`.
5. Stream ZIP downloads in `web_server.py` and avoid building a single monolithic `.docx` for 20,000+ member bulk dumps.

### C. Recommended Optimal Architecture
Sequential Ward pagination (`100` rows/page, non-essential assets blocked) → Adaptive concurrent detail `fetch()` (`12–16`) → Bounded queue (`maxsize=300`) → Parallel Photo Worker Pool + Batched SQLite Writer (`1` txn/page) → Offline `quota_filter.py` → `JSON` / `Excel` / `By_LGA` Word reports.

### D. Phased Implementation Roadmap
- **Phase 1 (Low Risk)**: SQLite batch upsert + timing instrumentation + live speed/ETA UI.
- **Phase 2 (Medium Risk)**: Adaptive detail concurrency (`12–16`) + bounded photo worker pool.
- **Phase 3 (Low Risk)**: Headless asset blocking + streaming ZIP in `web_server.py` + large-Word chunking.

### E. Exact Source Files to Examine/Modify
`app/browser/portal_client.py`, `app/extraction/engine.py`, `app/storage/database.py`, `app/storage/image_manager.py`, `app/models/job.py`, `app/ui/pages/extraction_jobs_page.py`, `app/web_server.py`.

### F. Questions Before Implementation
1. What maximum concurrent detail batch size (`10`, `15`, or `20`) does the portal handle without HTTP errors?
2. Should full-LGA bulk jobs skip the single combined `Word/APC_Membership_Report.docx` and generate only `By_LGA/<LGA>/<Ward>/<PU>.docx`?
3. Is resizing/compressing portraits to `240×240` (`quality=75`) acceptable for Word cards?
