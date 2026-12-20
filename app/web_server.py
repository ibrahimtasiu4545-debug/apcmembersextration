"""Standalone LAN Web Viewer for APC Membership Data Extraction & Reporting System.

Run with:
    python -m app.web_server

Accessible from any PC on the same local network at http://<HOST-IP>:8080
Reads live from SQLite (WAL mode) without interfering with active desktop extractions.
"""

from __future__ import annotations

import html
import socket
import tempfile
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from app.config.constants import KATSINA_LGAS
from app.config.settings import AppSettings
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


def _layout(title: str, active: str, body_html: str) -> bytes:
    nav_links = [
        ("/", "Dashboard", "dash"),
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
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; margin-bottom: 20px; }}
  .card {{ background: #FFF; border: 1px solid #E2E8F0; border-radius: 10px; padding: 16px; margin-bottom: 18px; }}
  .kpi {{ border-left: 4px solid #0B5D3B; }}
  .kpi .lbl {{ font-size: 12px; color: #64748B; font-weight: 600; }}
  .kpi .val {{ font-size: 24px; font-weight: 700; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 9px 10px; border-bottom: 1px solid #E2E8F0; }}
  th {{ background: #F8FAFC; color: #475569; font-weight: 600; }}
  .btn {{ display: inline-block; background: #0B5D3B; color: #FFF; padding: 7px 13px; border-radius: 6px; text-decoration: none; font-size: 12px; font-weight: 600; border: none; cursor: pointer; }}
  .btn.sec {{ background: #FFF; color: #1E293B; border: 1px solid #CBD5E1; }}
  input, select {{ padding: 7px 10px; border: 1px solid #CBD5E1; border-radius: 6px; font-size: 13px; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; background: #E8F3EE; color: #0B5D3B; }}
</style>
</head>
<body>
  <div class="sidebar">
    <h2>APC Data System</h2>
    <p>Network Web Viewer</p>
    {nav_html}
  </div>
  <div class="main">{body_html}</div>
</body>
</html>"""
    return page.encode("utf-8")


class WebViewerHandler(BaseHTTPRequestHandler):
    settings: AppSettings
    db: DatabaseManager

    def log_message(self, format: str, *args) -> None:
        return  # Keep console clean

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/":
            self._handle_dashboard()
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

    def _send_html(self, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle_dashboard(self) -> None:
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
                f"<td><span class='badge'>{html.escape(j.status.value)}</span></td>"
                f"<td>{html.escape(j.current_lga or '—')} / {html.escape(j.current_ward or '—')} ({ward_prog})</td>"
                f"<td>{j.records_saved:,}</td>"
                f"<td>{j.failed_records_count:,}</td>"
                f"<td><a class='btn' href='/downloads?job_id={urllib.parse.quote(j.job_id)}'>Files</a></td>"
                f"</tr>"
            )

        body = f"""
        <h1>Operations Dashboard <span style="font-size:13px;color:#64748B;">(Auto-refresh every 10s)</span></h1>
        <meta http-equiv="refresh" content="10">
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
            <thead><tr><th>Job ID</th><th>Job Name</th><th>Status</th><th>Current LGA / Ward</th><th>Saved</th><th>Errors</th><th>Action</th></tr></thead>
            <tbody>{rows_html}</tbody>
          </table>
        </div>
        """
        self._send_html(_layout("Dashboard", "dash", body))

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
        if job and job.job_output_dir:
            job_dir = Path(job.job_output_dir).resolve()
            if job_dir.exists():
                for fp in sorted(job_dir.rglob("*")):
                    if fp.is_file() and fp.suffix.lower() in (".xlsx", ".docx", ".json"):
                        rel = str(fp.relative_to(exports_root)).replace("\\", "/")
                        dl_url = f"/download-file?path={urllib.parse.quote(rel)}"
                        files_html += (
                            f"<tr>"
                            f"<td>{html.escape(fp.name)}</td>"
                            f"<td>{html.escape(str(fp.parent.relative_to(job_dir)))}</td>"
                            f"<td>{fp.stat().st_size / 1024:.1f} KB</td>"
                            f"<td><a class='btn' href='{dl_url}'>Download</a></td>"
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
        if not job or not job.job_output_dir:
            self.send_error(404, "Job folder not found")
            return
        src_dir = Path(job.job_output_dir)
        if not src_dir.exists():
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


def run_web_server(host: str = "0.0.0.0", port: int = 8080) -> None:
    settings = AppSettings.load()
    db = DatabaseManager(settings.database_path)

    class BoundHandler(WebViewerHandler):
        pass

    BoundHandler.settings = settings
    BoundHandler.db = db

    server = ThreadingHTTPServer((host, port), BoundHandler)
    lan_ip = get_lan_ip()
    print(f"APC Membership Web Viewer running at:")
    print(f"  Local:   http://127.0.0.1:{port}")
    print(f"  Network: http://{lan_ip}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    run_web_server()
