# APC Membership Data Extraction & Reporting System

A standalone Windows desktop application built with **Python**, **PySide6**, **Playwright**, **Pandas**, **OpenPyXL**, **python-docx**, **Pillow**, and **SQLite** to automate authorized extraction of APC membership records from `https://apcregistration.com/admin/login`, store structured JSON data, and generate formatted Excel and Word reports.

## Project Structure

```text
app/
  main.py                     # Desktop application entry point
  config/
    constants.py              # Katsina 34 LGAs, field schemas, enums
    settings.py               # Persistent settings & PyInstaller path helpers
  core/
    exceptions.py             # Domain exception hierarchy
    logging_config.py         # Rotating file + console logging with secret redaction
    security.py               # Keyring / encrypted credential store & archive encryption
  models/
    job.py                    # ExtractionConfig, ExtractionJob, PageCheckpoint, FailedRecord
    member.py                 # MemberRecord & metadata serialization
    portal.py                 # PortalStatus, FilterOptions
  storage/
    database.py               # Thread-safe SQLite repository & live dashboard stats
    json_store.py             # Standardized job folder hierarchy & JSON exporter
    image_manager.py          # Photo storage & deduplication by Member ID
    retention.py              # Retention policy & administrative deletion
  browser/
    playwright_service.py     # Controlled Chromium session (visible/headless, session state)
    portal_client.py          # Portal connection, login, filter inspection, pagination, details
    selectors.py              # Semantic locator candidates
  extraction/
    engine.py                 # Orchestration, checkpoints, retries, pause/resume/cancel
    validator.py              # Member ID validation & sensitive field enforcement
    worker.py                 # QThread background worker for responsive GUI
  reporting/
    excel_reporter.py         # Multi-sheet OpenPyXL workbook generator
    word_reporter.py          # python-docx aggregate & individual member profile generator
  ui/
    theme.py                  # Enterprise QSS stylesheet
    main_window.py            # Main window with sidebar navigation
    widgets/stat_card.py      # Dashboard KPI card widget
    pages/                    # Dashboard, Portal Config, Setup, Jobs, Records, Reports, History, Settings
tests/                        # Automated unit tests
requirements.txt
run.py
```

## Installation & Setup

1. **Create and activate a virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. **Install Python dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```

3. **Install Playwright Chromium browser:**
   ```powershell
   playwright install chromium
   ```

## Running the Application

```powershell
python run.py
```

### First-Time Administrator Workflow
1. Open **Portal Configuration**, verify `https://apcregistration.com/admin/login`, enter your authorized administrator credentials, and click **Save Credentials**.
2. Click **Test Connection** and **Test Login** to verify portal reachability and authentication (complete any CAPTCHA/OTP manually if prompted in the visible browser).
3. Click **Test Navigation** to verify access to `Members -> All Members` and inspect available LGA filters.
4. Go to **New Extraction** (or **Extraction Setup**), select Katsina State and target LGAs/Wards, keep **Sample Limit** at `10` for an initial verification run, and click **Confirm & Start Extraction**.
5. Review the generated JSON, Excel, and Word outputs in `APC_Membership_Exports/Extraction_Job_001/` before running larger jobs.

## Running Unit Tests

```powershell
pytest -v
```

## Packaging as a Windows Executable (PyInstaller)

```powershell
pip install pyinstaller
pyinstaller --noconfirm --windowed --name "APC_Membership_System" --add-data "app;app" run.py
```
Note: Playwright browser binaries should either be bundled or installed via `playwright install chromium` on the target machine.
