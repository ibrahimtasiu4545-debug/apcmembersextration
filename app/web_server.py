"""Standalone LAN Web Interface for APC Membership Data Extraction & Reporting System.

Run with:
    python -m app.web_server

Accessible from any PC on the same local network at http://<HOST-IP>:8080
Supports live monitoring, extraction setup, starting/pausing/resuming/cancelling jobs,
browsing extracted records, and downloading reports.
"""

from __future__ import annotations

import argparse
import html
import socket
import tempfile
import threading
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from app.config.constants import (
    DEFAULT_SELECTED_FIELDS,
    JobStatus,
    KATSINA_LGAS,
    OutputFormat,
    TARGET_STATE,
)
from app.config.settings import AppSettings, get_default_data_dir
from app.core.logging_config import setup_logging
from app.core.security import CredentialManager
from app.extraction.engine import ExtractionEngine
from app.extraction.metrics import JobTelemetry
from app.models.job import ExtractionConfig, ExtractionJob
from app.storage.database import DatabaseManager
from app.storage.json_store import (
    DEFAULT_ZIP_INCLUDE_FOLDERS,
    create_job_bundle_zip,
    get_job_lga_prefix,
)


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


class WebJobRunner:
    """Thread-safe background extraction runner for the LAN web interface."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: AppSettings,
        cred_mgr: CredentialManager,
    ) -> None:
        self.db = db
        self.settings = settings
        self.cred_mgr = cred_mgr
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._engine: Optional[ExtractionEngine] = None
        self._active_job_id: Optional[str] = None
        self._logs: deque[str] = deque(maxlen=250)
        self._telemetry: Optional[JobTelemetry] = None
        self._last_error: Optional[str] = None

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def get_active_job_id(self) -> Optional[str]:
        with self._lock:
            return self._active_job_id

    def get_recent_logs(self, limit: int = 120) -> list[str]:
        with self._lock:
            return list(self._logs)[-limit:]

    def get_telemetry(self) -> Optional[JobTelemetry]:
        with self._lock:
            return self._telemetry

    def get_last_error(self) -> Optional[str]:
        with self._lock:
            return self._last_error

    def _get_credentials(self) -> tuple[Optional[str], Optional[str], Optional[str]]:
        username = self.settings.portal_username.strip()
        if not username:
            return None, None, "Portal username is not configured. Save portal credentials on Extraction Setup first."
        password = self.cred_mgr.get_password(username)
        if not password:
            return None, None, "Portal password is not saved on this PC. Enter and save portal credentials on Extraction Setup first."
        return username, password, None

    def start_new_job(self, config: ExtractionConfig) -> tuple[bool, str]:
        with self._lock:
            if self.is_running():
                return False, f"Job {self._active_job_id} is already running. Pause or cancel it first."
            username, password, err = self._get_credentials()
            if err or not username or not password:
                return False, err or "Missing credentials."

            seq = self.db.next_job_sequence_number()
            job_id = f"Extraction_Job_{seq:03d}"
            job = ExtractionJob(job_id=job_id, config=config, status=JobStatus.PENDING)
            self.db.create_job(job)
            self._launch_locked(job, username, password)
            return True, f"Started {job_id} ({config.job_name})."

    def resume_job(self, job_id: str) -> tuple[bool, str]:
        with self._lock:
            if self.is_running():
                return False, f"Job {self._active_job_id} is already running. Pause or cancel it first."
            username, password, err = self._get_credentials()
            if err or not username or not password:
                return False, err or "Missing credentials."

            job = self.db.get_job(job_id)
            if not job:
                return False, f"Job '{job_id}' was not found."
            self._launch_locked(job, username, password)
            return True, f"Resumed {job_id} ({job.config.job_name}) from last checkpoint."

    def pause_active(self) -> tuple[bool, str]:
        with self._lock:
            if not self.is_running() or not self._engine:
                return False, "No active web extraction job is currently running."
            self._engine.request_pause()
            self._logs.append("Pause requested from web UI; stopping at next safe checkpoint...")
            return True, f"Pause requested for {self._active_job_id}. Waiting for safe checkpoint..."

    def cancel_active(self) -> tuple[bool, str]:
        with self._lock:
            if not self.is_running() or not self._engine:
                return False, "No active web extraction job is currently running."
            self._engine.request_cancel()
            self._logs.append("Cancellation requested from web UI; stopping safely...")
            return True, f"Cancellation requested for {self._active_job_id}."

    def _launch_locked(self, job: ExtractionJob, username: str, password: str) -> None:
        session_path = get_default_data_dir() / "session_state.json"
        engine = ExtractionEngine(
            db=self.db,
            exports_root=Path(self.settings.exports_root_dir),
            session_state_path=session_path,
            db_batch_size=self.settings.db_batch_size,
        )
        self._engine = engine
        self._active_job_id = job.job_id
        self._telemetry = None
        self._last_error = None
        self._logs.append(f"--- Starting {job.job_id}: {job.config.job_name} ---")

        def _on_log(msg: str) -> None:
            with self._lock:
                self._logs.append(msg)

        def _on_telemetry(t: JobTelemetry) -> None:
            with self._lock:
                self._telemetry = t

        def _run() -> None:
            try:
                engine.run_job(
                    job=job,
                    username=username,
                    password=password,
                    on_log=_on_log,
                    on_telemetry=_on_telemetry,
                )
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
                    self._logs.append(f"ERROR: {exc}")
            finally:
                with self._lock:
                    self._engine = None

        thread = threading.Thread(target=_run, name=f"web-job-{job.job_id}", daemon=True)
        self._thread = thread
        thread.start()


def _resolve_job_dir(job: ExtractionJob, exports_root: Path) -> Optional[Path]:
    """Resolve a job's export directory even if the project was moved to another drive."""
    if job.job_output_dir:
        candidate = Path(job.job_output_dir)
        if candidate.exists():
            try:
                candidate.resolve().relative_to(exports_root.resolve())
                return candidate.resolve()
            except ValueError:
                pass
    fallback = (exports_root / job.job_id).resolve()
    if fallback.exists():
        return fallback
    if job.job_output_dir and Path(job.job_output_dir).exists():
        return Path(job.job_output_dir).resolve()
    return None


def _layout(title: str, active: str, body_html: str, extra_head: str = "") -> bytes:
    nav_links = [
        ("/", "Dashboard", "dash"),
        ("/setup", "Extraction Setup", "setup"),
        ("/jobs", "Extraction Jobs", "jobs"),
        ("/records", "Extracted Records", "records"),
        ("/downloads", "Downloads & Files", "downloads"),
    ]
    nav_html = "".join(
        f'<a href="{href}" class="nav-link {"active" if active == key else ""}">{label}</a>'
        for href, label, key in nav_links
    )
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{extra_head}
<title>{html.escape(title)} — APC Membership System</title>
<style>
  body {{ margin: 0; font-family: "Segoe UI", Calibri, sans-serif; background: #F1F5F9; color: #0F172A; display: flex; min-height: 100vh; }}
  .sidebar {{ width: 230px; background: #0F172A; color: #F8FAFC; padding: 24px 14px; flex-shrink: 0; }}
  .sidebar h2 {{ margin: 0 0 4px; font-size: 16px; }}
  .sidebar p {{ margin: 0 0 20px; font-size: 11px; color: #94A3B8; }}
  .nav-link {{ display: block; color: #CBD5E1; text-decoration: none; padding: 10px 14px; border-radius: 8px; margin-bottom: 6px; font-size: 13px; font-weight: 500; }}
  .nav-link:hover {{ background: #1E293B; color: #FFF; }}
  .nav-link.active {{ background: #0B5D3B; color: #FFF; font-weight: 600; }}
  .main {{ flex: 1; padding: 24px 28px; overflow-x: auto; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 14px; margin-bottom: 20px; }}
  .card {{ background: #FFF; border: 1px solid #E2E8F0; border-radius: 10px; padding: 16px; margin-bottom: 18px; }}
  .kpi {{ border-left: 4px solid #0B5D3B; }}
  .kpi .lbl {{ font-size: 12px; color: #64748B; font-weight: 600; }}
  .kpi .val {{ font-size: 24px; font-weight: 700; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 9px 10px; border-bottom: 1px solid #E2E8F0; }}
  th {{ background: #F8FAFC; color: #475569; font-weight: 600; }}
  .btn {{ display: inline-block; background: #0B5D3B; color: #FFF; padding: 7px 13px; border-radius: 6px; text-decoration: none; font-size: 12px; font-weight: 600; border: none; cursor: pointer; }}
  .btn:hover {{ background: #094A2F; }}
  .btn.sec {{ background: #FFF; color: #1E293B; border: 1px solid #CBD5E1; }}
  .btn.sec:hover {{ background: #F8FAFC; }}
  .btn.warn {{ background: #D97706; color: #FFF; }}
  .btn.danger {{ background: #DC2626; color: #FFF; }}
  .btn.sm {{ padding: 4px 10px; font-size: 11px; }}
  input[type=text], input[type=password], input[type=number], select {{ padding: 7px 10px; border: 1px solid #CBD5E1; border-radius: 6px; font-size: 13px; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; background: #E8F3EE; color: #0B5D3B; }}
  .badge.running {{ background: #DBEAFE; color: #1D4ED8; }}
  .badge.paused {{ background: #FEF3C7; color: #B45309; }}
  .badge.failed {{ background: #FEE2E2; color: #B91C1C; }}
  .alert {{ padding: 11px 14px; border-radius: 8px; margin-bottom: 16px; font-size: 13px; font-weight: 500; }}
  .alert.ok {{ background: #ECFDF5; color: #065F46; border: 1px solid #A7F3D0; }}
  .alert.err {{ background: #FEF2F2; color: #991B1B; border: 1px solid #FECACA; }}
  .form-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; }}
  .field label {{ display: block; font-size: 12px; font-weight: 600; color: #475569; margin-bottom: 5px; }}
  .field input[type=text], .field input[type=password], .field input[type=number], .field select {{ width: 100%; box-sizing: border-box; }}
  .lga-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 6px 12px; max-height: 220px; overflow-y: auto; padding: 10px; border: 1px solid #E2E8F0; border-radius: 8px; background: #F8FAFC; }}
  .lga-grid label {{ font-size: 12px; display: flex; align-items: center; gap: 6px; cursor: pointer; }}
  .log-box {{ background: #0F172A; color: #E2E8F0; font-family: Consolas, monospace; font-size: 12px; padding: 12px; border-radius: 8px; max-height: 280px; overflow-y: auto; white-space: pre-wrap; }}
  .inline-form {{ display: inline; margin: 0; }}
</style>
</head>
<body>
  <div class="sidebar">
    <h2>APC Data System</h2>
    <p>LAN Web Control Panel</p>
    {nav_html}
  </div>
  <div class="main">{body_html}</div>
</body>
</html>"""
    return page.encode("utf-8")


def _badge_class(status: JobStatus) -> str:
    if status == JobStatus.RUNNING:
        return "badge running"
    if status in (JobStatus.PAUSED, JobStatus.PENDING, JobStatus.WAITING_VERIFICATION):
        return "badge paused"
    if status in (JobStatus.FAILED, JobStatus.CANCELLED):
        return "badge failed"
    return "badge"


def _alert_html(qs: dict[str, list[str]]) -> str:
    msg = (qs.get("msg", [""])[0] or "").strip()
    err = (qs.get("err", [""])[0] or "").strip()
    parts = []
    if msg:
        parts.append(f'<div class="alert ok">{html.escape(msg)}</div>')
    if err:
        parts.append(f'<div class="alert err">{html.escape(err)}</div>')
    return "".join(parts)


class WebViewerHandler(BaseHTTPRequestHandler):
    settings: AppSettings
    db: DatabaseManager
    cred_mgr: CredentialManager
    runner: WebJobRunner

    def log_message(self, format: str, *args) -> None:
        return  # Keep console clean

    def _redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def _read_form_body(self) -> dict[str, list[str]]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(max(0, length)).decode("utf-8", errors="replace")
        return urllib.parse.parse_qs(raw, keep_blank_values=True)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/":
            self._handle_dashboard(qs)
        elif path == "/setup":
            self._handle_setup(qs)
        elif path == "/jobs":
            self._handle_jobs(qs)
        elif path == "/records":
            self._handle_records(qs)
        elif path == "/downloads":
            self._handle_downloads(qs)
        elif path == "/download-file":
            self._handle_download_file(qs)
        elif path == "/download-zip":
            self._handle_download_zip(qs)
        else:
            self.send_error(404, "Page not found")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        form = self._read_form_body()

        if path == "/jobs/start":
            self._handle_post_start_job(form)
        elif path == "/jobs/resume":
            self._handle_post_resume_job(form)
        elif path == "/jobs/pause":
            ok, msg = self.runner.pause_active()
            key = "msg" if ok else "err"
            self._redirect(f"/jobs?{key}={urllib.parse.quote(msg)}")
        elif path == "/jobs/cancel":
            ok, msg = self.runner.cancel_active()
            key = "msg" if ok else "err"
            self._redirect(f"/jobs?{key}={urllib.parse.quote(msg)}")
        elif path == "/portal-credentials":
            self._handle_post_credentials(form)
        else:
            self.send_error(404, "Endpoint not found")

    def _send_html(self, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _job_action_buttons(self, j: ExtractionJob) -> str:
        active_id = self.runner.get_active_job_id()
        is_web_running = self.runner.is_running() and active_id == j.job_id
        btns = []
        if is_web_running:
            btns.append(
                '<form class="inline-form" method="post" action="/jobs/pause">'
                '<button type="submit" class="btn warn sm">Pause</button></form>'
            )
            btns.append(
                '<form class="inline-form" method="post" action="/jobs/cancel">'
                '<button type="submit" class="btn danger sm">Cancel</button></form>'
            )
        elif j.status in (
            JobStatus.PAUSED,
            JobStatus.PENDING,
            JobStatus.RUNNING,
            JobStatus.WAITING_VERIFICATION,
            JobStatus.FAILED,
        ) and not self.runner.is_running():
            btns.append(
                f'<form class="inline-form" method="post" action="/jobs/resume">'
                f'<input type="hidden" name="job_id" value="{html.escape(j.job_id)}">'
                f'<button type="submit" class="btn sm">Resume</button></form>'
            )
        btns.append(
            f'<a class="btn sec sm" href="/downloads?job_id={urllib.parse.quote(j.job_id)}">Files</a>'
        )
        return " ".join(btns)

    def _handle_dashboard(self, qs: dict[str, list[str]]) -> None:
        stats = self.db.get_dashboard_stats()
        jobs = self.db.list_jobs(limit=25)
        rows_html = ""
        for j in jobs:
            ward_prog = (
                f"{j.current_ward_index}/{j.total_wards_in_lga}"
                if j.total_wards_in_lga
                else "—"
            )
            rows_html += (
                f"<tr>"
                f"<td><b>{html.escape(j.job_id)}</b></td>"
                f"<td>{html.escape(j.config.job_name)}</td>"
                f"<td><span class='{_badge_class(j.status)}'>{html.escape(j.status.value)}</span></td>"
                f"<td>{html.escape(j.current_lga or '—')} / {html.escape(j.current_ward or '—')} ({ward_prog})</td>"
                f"<td>{j.records_saved:,}</td>"
                f"<td>{j.failed_records_count:,}</td>"
                f"<td style='white-space:nowrap;'>{self._job_action_buttons(j)}</td>"
                f"</tr>"
            )

        body = f"""
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;">
          <h1 style="margin:0;">Operations Dashboard <span style="font-size:13px;color:#64748B;">(Auto-refresh 10s)</span></h1>
          <div style="display:flex;gap:8px;">
            <a class="btn" href="/setup">+ New Extraction</a>
            <a class="btn sec" href="/jobs">Live Jobs Monitor</a>
          </div>
        </div>
        {_alert_html(qs)}
        <div class="grid">
          <div class="card kpi"><div class="lbl">Records Extracted</div><div class="val">{stats['records_extracted']:,}</div></div>
          <div class="card kpi"><div class="lbl">LGAs Covered</div><div class="val">{stats['lgas_covered']:,}</div></div>
          <div class="card kpi"><div class="lbl">Wards Processed</div><div class="val">{stats['wards_processed']:,}</div></div>
          <div class="card kpi"><div class="lbl">Completed Jobs</div><div class="val">{stats['completed_jobs']:,}</div></div>
          <div class="card kpi"><div class="lbl">Pending / Active Jobs</div><div class="val">{stats['pending_jobs']:,}</div></div>
          <div class="card kpi"><div class="lbl">Available Reports</div><div class="val">{stats['available_reports']:,}</div></div>
        </div>
        <div class="card">
          <h3>Extraction Jobs</h3>
          <table>
            <thead><tr><th>Job ID</th><th>Job Name</th><th>Status</th><th>Current LGA / Ward</th><th>Saved</th><th>Errors</th><th>Actions</th></tr></thead>
            <tbody>{rows_html or '<tr><td colspan="7">No extraction jobs yet. Click "+ New Extraction" to start.</td></tr>'}</tbody>
          </table>
        </div>
        """
        self._send_html(
            _layout("Dashboard", "dash", body, extra_head='<meta http-equiv="refresh" content="10">')
        )

    def _handle_setup(self, qs: dict[str, list[str]]) -> None:
        has_user = bool(self.settings.portal_username.strip())
        has_pass = bool(has_user and self.cred_mgr.get_password(self.settings.portal_username.strip()))
        cred_status = (
            f"<span class='badge'>Configured ({html.escape(self.settings.portal_username)})</span>"
            if (has_user and has_pass)
            else "<span class='badge failed'>Credentials Required</span>"
        )

        lga_checks = "".join(
            f'<label><input type="checkbox" name="lgas" value="{html.escape(lga)}"> {html.escape(lga)}</label>'
            for lga in KATSINA_LGAS
        )

        running_banner = ""
        if self.runner.is_running():
            running_banner = (
                f'<div class="alert err">Job <b>{html.escape(self.runner.get_active_job_id() or "")}</b> '
                f'is currently running. <a href="/jobs">Open Live Jobs Monitor</a> to pause or cancel it before starting a new job.</div>'
            )

        body = f"""
        <h1>Extraction Setup</h1>
        {_alert_html(qs)}
        {running_banner}

        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px;">
            <h3 style="margin:0;">New Extraction Job</h3>
            <div>Portal Login: {cred_status}</div>
          </div>
          <form method="post" action="/jobs/start">
            <div class="form-grid">
              <div class="field">
                <label>Job Name</label>
                <input type="text" name="job_name" value="Katsina Extraction" required>
              </div>
              <div class="field">
                <label>Page Size</label>
                <select name="page_size">
                  <option value="25">25 per page</option>
                  <option value="50">50 per page</option>
                  <option value="100" selected>100 per page (Fastest)</option>
                </select>
              </div>
              <div class="field">
                <label>Gender Filter</label>
                <select name="gender">
                  <option value="">All Genders</option>
                  <option value="Male">Male Only</option>
                  <option value="Female">Female Only</option>
                </select>
              </div>
              <div class="field">
                <label>Age Group Filter</label>
                <select name="age_group">
                  <option value="">All Ages</option>
                  <option value="18-35">18–35</option>
                  <option value="36-49">36–49</option>
                  <option value="50+">50+</option>
                </select>
              </div>
              <div class="field">
                <label>Sample Limit (Optional)</label>
                <input type="number" name="sample_limit" min="1" placeholder="Leave blank for full extraction">
              </div>
              <div class="field">
                <label>Members per Polling Unit (Optional)</label>
                <input type="number" name="members_per_pu" min="1" placeholder="Leave blank for all members">
              </div>
            </div>

            <div style="margin-top:16px;">
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                <label style="font-size:12px;font-weight:600;color:#475569;">Target LGAs (leave all unchecked to extract all 34 Katsina LGAs)</label>
                <div>
                  <button type="button" class="btn sec sm" onclick="document.querySelectorAll('input[name=lgas]').forEach(c=>c.checked=true)">Select All</button>
                  <button type="button" class="btn sec sm" onclick="document.querySelectorAll('input[name=lgas]').forEach(c=>c.checked=false)">Clear</button>
                </div>
              </div>
              <div class="lga-grid">{lga_checks}</div>
            </div>

            <div style="margin-top:16px;display:flex;gap:18px;flex-wrap:wrap;font-size:13px;">
              <label><input type="checkbox" name="extract_details" value="1" checked> Extract Member Details</label>
              <label><input type="checkbox" name="capture_photos" value="1" checked> Capture Photos</label>
              <label><input type="checkbox" name="headless" value="1" checked> Headless Browser (Recommended)</label>
              <label><input type="checkbox" name="fmt" value="JSON" checked> JSON</label>
              <label><input type="checkbox" name="fmt" value="EXCEL" checked> Excel</label>
              <label><input type="checkbox" name="fmt" value="WORD" checked> Word</label>
            </div>

            <div style="margin-top:18px;">
              <button type="submit" class="btn">Start Extraction Job</button>
            </div>
          </form>
        </div>

        <div class="card">
          <h3 style="margin-top:0;">Portal Login Credentials (Optional Update)</h3>
          <p style="font-size:12px;color:#64748B;margin-top:0;">
            Saved securely on the host PC via OS Credential Manager (never written in plaintext).
          </p>
          <form method="post" action="/portal-credentials" class="form-grid" style="align-items:end;">
            <div class="field">
              <label>Portal Username / Email</label>
              <input type="text" name="portal_username" value="{html.escape(self.settings.portal_username)}" required>
            </div>
            <div class="field">
              <label>Portal Password</label>
              <input type="password" name="portal_password" placeholder="Enter password to save or update" required>
            </div>
            <div>
              <button type="submit" class="btn sec">Save Credentials</button>
            </div>
          </form>
        </div>
        """
        self._send_html(_layout("Extraction Setup", "setup", body))

    def _handle_jobs(self, qs: dict[str, list[str]]) -> None:
        jobs = self.db.list_jobs(limit=50)
        active_id = self.runner.get_active_job_id()
        active_job = self.db.get_job(active_id) if active_id else (jobs[0] if jobs else None)
        is_running = self.runner.is_running()
        telemetry = self.runner.get_telemetry()

        active_card = ""
        if active_job:
            t_html = ""
            if telemetry and active_id == active_job.job_id:
                t_html = (
                    f"<p style='font-size:13px;margin:6px 0;'>"
                    f"<b>Speed:</b> {telemetry.current_rpm:.1f} rec/min (Avg: {telemetry.avg_rpm:.1f}) &nbsp;|&nbsp; "
                    f"<b>ETA:</b> {html.escape(telemetry.eta_display)} &nbsp;|&nbsp; "
                    f"<b>Concurrency:</b> {telemetry.current_concurrency} &nbsp;|&nbsp; "
                    f"<b>Photos:</b> {telemetry.photos_processed:,}/{telemetry.photos_discovered:,}</p>"
                )
            ward_prog = (
                f"{active_job.current_ward_index}/{active_job.total_wards_in_lga}"
                if active_job.total_wards_in_lga
                else "—"
            )
            active_card = f"""
            <div class="card">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
                <div>
                  <h3 style="margin:0;">{html.escape(active_job.job_id)} — {html.escape(active_job.config.job_name)}</h3>
                  <p style="margin:4px 0 0;font-size:13px;color:#475569;">
                    Status: <span class="{_badge_class(active_job.status)}">{html.escape(active_job.status.value)}</span>
                    &nbsp;|&nbsp; LGA: <b>{html.escape(active_job.current_lga or '—')}</b>
                    &nbsp;|&nbsp; Ward: <b>{html.escape(active_job.current_ward or '—')}</b> ({ward_prog})
                    &nbsp;|&nbsp; Page: <b>{active_job.current_page}</b>
                  </p>
                  <p style="margin:4px 0 0;font-size:13px;">
                    Fetched: <b>{active_job.records_discovered:,}</b> &nbsp;|&nbsp;
                    Saved: <b>{active_job.records_saved:,}</b> &nbsp;|&nbsp;
                    Duplicates: <b>{active_job.duplicates_detected:,}</b> &nbsp;|&nbsp;
                    Failed: <b>{active_job.failed_records_count:,}</b>
                  </p>
                  {t_html}
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap;">
                  {self._job_action_buttons(active_job)}
                </div>
              </div>
            </div>
            """

        logs = self.runner.get_recent_logs(120)
        logs_html = html.escape("\n".join(logs)) if logs else "No web session logs yet."

        rows_html = ""
        for j in jobs:
            ward_prog = f"{j.current_ward_index}/{j.total_wards_in_lga}" if j.total_wards_in_lga else "—"
            rows_html += (
                f"<tr>"
                f"<td><b>{html.escape(j.job_id)}</b></td>"
                f"<td>{html.escape(j.config.job_name)}</td>"
                f"<td><span class='{_badge_class(j.status)}'>{html.escape(j.status.value)}</span></td>"
                f"<td>{html.escape(j.current_lga or '—')} / {html.escape(j.current_ward or '—')} ({ward_prog})</td>"
                f"<td>{j.records_saved:,}</td>"
                f"<td>{j.duplicates_detected:,}</td>"
                f"<td>{j.failed_records_count:,}</td>"
                f"<td style='white-space:nowrap;'>{self._job_action_buttons(j)}</td>"
                f"</tr>"
            )

        body = f"""
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;">
          <h1 style="margin:0;">Extraction Jobs & Live Monitor</h1>
          <a class="btn" href="/setup">+ New Extraction</a>
        </div>
        {_alert_html(qs)}
        {active_card}
        <div class="card">
          <h3 style="margin-top:0;">Live Execution Log</h3>
          <div class="log-box">{logs_html}</div>
        </div>
        <div class="card">
          <h3 style="margin-top:0;">All Extraction Jobs</h3>
          <table>
            <thead><tr><th>Job ID</th><th>Job Name</th><th>Status</th><th>Current LGA / Ward</th><th>Saved</th><th>Dups</th><th>Failed</th><th>Actions</th></tr></thead>
            <tbody>{rows_html or '<tr><td colspan="8">No jobs found.</td></tr>'}</tbody>
          </table>
        </div>
        """
        refresh_head = '<meta http-equiv="refresh" content="5">' if is_running else '<meta http-equiv="refresh" content="15">'
        self._send_html(_layout("Extraction Jobs", "jobs", body, extra_head=refresh_head))

    def _handle_post_start_job(self, form: dict[str, list[str]]) -> None:
        job_name = (form.get("job_name", [""])[0] or "").strip() or "Katsina Extraction"
        lgas = [x.strip() for x in form.get("lgas", []) if x.strip()]
        raw_fmts = [x.strip() for x in form.get("fmt", []) if x.strip()]
        output_formats = []
        for f in raw_fmts:
            try:
                output_formats.append(OutputFormat(f))
            except ValueError:
                pass
        if not output_formats:
            output_formats = [OutputFormat.JSON]

        def _opt_int(key: str) -> Optional[int]:
            val = (form.get(key, [""])[0] or "").strip()
            if not val:
                return None
            try:
                n = int(val)
                return n if n > 0 else None
            except ValueError:
                return None

        page_size = _opt_int("page_size") or 100
        sample_limit = _opt_int("sample_limit")
        members_per_pu = _opt_int("members_per_pu")
        gender = (form.get("gender", [""])[0] or "").strip() or None
        age_group = (form.get("age_group", [""])[0] or "").strip() or None

        cfg = ExtractionConfig(
            job_name=job_name,
            portal_url=self.settings.portal_url,
            login_url=self.settings.login_url,
            state=TARGET_STATE,
            lgas=lgas,
            selected_fields=list(DEFAULT_SELECTED_FIELDS),
            extract_details=("extract_details" in form),
            capture_photos=("capture_photos" in form) and self.settings.allow_photo_capture,
            output_formats=output_formats,
            page_size=page_size,
            page_delay_seconds=self.settings.default_delay_seconds,
            detail_delay_seconds=self.settings.default_detail_delay_seconds,
            max_retries=self.settings.default_max_retries,
            headless=("headless" in form),
            sample_limit=sample_limit,
            members_per_polling_unit=members_per_pu,
            gender=gender,
            age_group=age_group,
            destination_dir=self.settings.exports_root_dir,
            initiated_by="Web User",
        )
        ok, msg = self.runner.start_new_job(cfg)
        target = "/jobs" if ok else "/setup"
        key = "msg" if ok else "err"
        self._redirect(f"{target}?{key}={urllib.parse.quote(msg)}")

    def _handle_post_resume_job(self, form: dict[str, list[str]]) -> None:
        job_id = (form.get("job_id", [""])[0] or "").strip()
        ok, msg = self.runner.resume_job(job_id)
        key = "msg" if ok else "err"
        self._redirect(f"/jobs?{key}={urllib.parse.quote(msg)}")

    def _handle_post_credentials(self, form: dict[str, list[str]]) -> None:
        username = (form.get("portal_username", [""])[0] or "").strip()
        password = form.get("portal_password", [""])[0] or ""
        if not username or not password:
            self._redirect("/setup?err=" + urllib.parse.quote("Both username and password are required."))
            return
        try:
            self.settings.portal_username = username
            self.settings.save()
            self.cred_mgr.save_password(username, password)
            self._redirect("/setup?msg=" + urllib.parse.quote(f"Saved portal credentials for {username}."))
        except Exception as exc:
            self._redirect("/setup?err=" + urllib.parse.quote(f"Failed to save credentials: {exc}"))

    def _handle_records(self, qs: dict[str, list[str]]) -> None:
        lga = (qs.get("lga", [""])[0] or "").strip() or None
        search = (qs.get("q", [""])[0] or "").strip() or None
        members = self.db.get_members(lga=lga, search=search, limit=250)

        lga_opts = '<option value="">All LGAs</option>' + "".join(
            f'<option value="{html.escape(x)}" {"selected" if lga == x else ""}>{html.escape(x)}</option>'
            for x in KATSINA_LGAS
        )
        rows_html = ""
        for m in members:
            name = m.full_name or " ".join(p for p in (m.first_name, m.middle_name, m.last_name) if p)
            rows_html += (
                f"<tr>"
                f"<td>{html.escape(m.member_id)}</td>"
                f"<td>{html.escape(name)}</td>"
                f"<td>{html.escape(m.gender or '')}</td>"
                f"<td>{html.escape(m.phone or '')}</td>"
                f"<td>{html.escape(m.lga or '')}</td>"
                f"<td>{html.escape(m.ward or '')}</td>"
                f"<td>{html.escape(m.polling_unit or '')}</td>"
                f"</tr>"
            )

        body = f"""
        <h1>Extracted Member Records</h1>
        <div class="card">
          <form method="get" action="/records" style="display:flex;gap:10px;flex-wrap:wrap;">
            <input type="text" name="q" value="{html.escape(search or '')}" placeholder="Search Member ID, Name, Phone..." style="flex:1;min-width:220px;">
            <select name="lga">{lga_opts}</select>
            <button type="submit" class="btn">Filter</button>
          </form>
        </div>
        <div class="card">
          <p style="font-size:12px;color:#64748B;">Showing up to 250 matching records.</p>
          <table>
            <thead><tr><th>Member ID</th><th>Full Name</th><th>Gender</th><th>Phone</th><th>LGA</th><th>Ward</th><th>Polling Unit</th></tr></thead>
            <tbody>{rows_html}</tbody>
          </table>
        </div>
        """
        self._send_html(_layout("Extracted Records", "records", body))

    def _handle_downloads(self, qs: dict[str, list[str]]) -> None:
        job_id = (qs.get("job_id", [""])[0] or "").strip()
        jobs = self.db.list_jobs(limit=50)
        if not job_id and jobs:
            job_id = jobs[0].job_id

        job_opts = "".join(
            f'<option value="{html.escape(j.job_id)}" {"selected" if j.job_id == job_id else ""}>'
            f'{html.escape(j.job_id)} — {html.escape(j.config.job_name)} ({j.records_saved:,} records)</option>'
            for j in jobs
        )

        files_html = ""
        exports_root = Path(self.settings.exports_root_dir).resolve()
        job = self.db.get_job(job_id) if job_id else None
        if job:
            job_dir = _resolve_job_dir(job, exports_root)
            if job_dir and job_dir.exists():
                for fp in sorted(job_dir.rglob("*")):
                    if fp.is_file() and fp.suffix.lower() in (".xlsx", ".docx", ".json"):
                        try:
                            rel = str(fp.relative_to(exports_root)).replace("\\", "/")
                        except ValueError:
                            continue
                        dl_url = f"/download-file?path={urllib.parse.quote(rel)}"
                        files_html += (
                            f"<tr>"
                            f"<td>{html.escape(fp.name)}</td>"
                            f"<td>{html.escape(str(fp.parent.relative_to(job_dir)))}</td>"
                            f"<td>{fp.stat().st_size / 1024:.1f} KB</td>"
                            f"<td><a class='btn sm' href='{dl_url}'>Download</a></td>"
                            f"</tr>"
                        )

        zip_btn = (
            f'<a class="btn" href="/download-zip?job_id={urllib.parse.quote(job_id)}">Download Reports Bundle (.zip — Excel, Word, By_LGA)</a>'
            if job_id
            else ""
        )

        body = f"""
        <h1>Downloads & Export Files</h1>
        <div class="card">
          <form method="get" action="/downloads" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
            <select name="job_id" onchange="this.form.submit()" style="flex:1;min-width:260px;">{job_opts}</select>
            {zip_btn}
          </form>
        </div>
        <div class="card">
          <table>
            <thead><tr><th>File Name</th><th>Folder (LGA / Ward)</th><th>Size</th><th>Download</th></tr></thead>
            <tbody>{files_html or '<tr><td colspan="4">No export files generated for this job yet.</td></tr>'}</tbody>
          </table>
        </div>
        """
        self._send_html(_layout("Downloads", "downloads", body))

    def _handle_download_file(self, qs: dict[str, list[str]]) -> None:
        rel = (qs.get("path", [""])[0] or "").strip()
        exports_root = Path(self.settings.exports_root_dir).resolve()
        target = (exports_root / rel).resolve()
        if not str(target).startswith(str(exports_root)) or not target.is_file():
            self.send_error(404, "File not found")
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{target.name}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle_download_zip(self, qs: dict[str, list[str]]) -> None:
        job_id = (qs.get("job_id", [""])[0] or "").strip()
        include_all = (qs.get("include_all", [""])[0] or "").strip() == "1"
        job = self.db.get_job(job_id) if job_id else None
        if not job:
            self.send_error(404, "Job not found")
            return
        exports_root = Path(self.settings.exports_root_dir).resolve()
        src_dir = _resolve_job_dir(job, exports_root)
        if not src_dir or not src_dir.exists():
            self.send_error(404, "Job folder missing")
            return
        folders = (
            ("Excel", "Word", "By_LGA", "JSON", "Photos", "Logs")
            if include_all
            else DEFAULT_ZIP_INCLUDE_FOLDERS
        )
        lga_prefix = get_job_lga_prefix(job)
        zip_name = f"{job_id}_{lga_prefix}_Reports.zip"
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_zip = Path(tmp_dir) / zip_name
            create_job_bundle_zip(src_dir, tmp_zip, include_folders=folders)
            file_size = tmp_zip.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{zip_name}"')
            self.send_header("Content-Length", str(file_size))
            self.end_headers()
            with open(tmp_zip, "rb") as fh:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)


def run_web_server(host: str = "0.0.0.0", port: int = 8080, auto_resume: bool = False) -> None:
    setup_logging()
    settings = AppSettings.load()
    db = DatabaseManager(settings.database_path)
    cred_mgr = CredentialManager()
    runner = WebJobRunner(db=db, settings=settings, cred_mgr=cred_mgr)

    if auto_resume and settings.auto_resume_unfinished_jobs:
        unfinished = db.get_latest_unfinished_job()
        if unfinished:
            ok, msg = runner.resume_job(unfinished.job_id)
            print(f"Auto-resume on startup: {msg}")

    class BoundHandler(WebViewerHandler):
        pass

    BoundHandler.settings = settings
    BoundHandler.db = db
    BoundHandler.cred_mgr = cred_mgr
    BoundHandler.runner = runner

    server = ThreadingHTTPServer((host, port), BoundHandler)
    lan_ip = get_lan_ip()
    print("APC Membership LAN Web Control Panel running at:")
    print(f"  Local:   http://127.0.0.1:{port}")
    print(f"  Network: http://{lan_ip}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="APC Membership LAN Web Control Panel")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--auto-resume", action="store_true")
    cli_args = parser.parse_args()
    run_web_server(host=cli_args.host, port=cli_args.port, auto_resume=cli_args.auto_resume)
