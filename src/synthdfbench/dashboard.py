"""A local dashboard for experiments, manual tool runs and saved reports."""

from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .dashboard_data import DashboardStore
from .dashboard_creation import CreationConflict, CreationJobs
from .dashboard_recording import MAX_REQUEST_BYTES, RecordingConflict, RecordingJobs
from .dashboard_extraction import ExtractionConflict, ExtractionJobs
from .dashboard_reporting import ReportingConflict, ReportingJobs
from .dashboard_robustness import RobustnessConflict, RobustnessJobs
from .errors import SynthDFBenchError

ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/run-meaning.js": ("run-meaning.js", "text/javascript; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/creation.js": ("creation.js", "text/javascript; charset=utf-8"),
          "/recording.js": ("recording.js", "text/javascript; charset=utf-8"),
          "/extraction.js": ("extraction.js", "text/javascript; charset=utf-8"),
          "/reporting.js": ("reporting.js", "text/javascript; charset=utf-8"),
          "/robustness.js": ("robustness.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}


def open_folder(path: Path) -> None:
    if not path.is_dir():
        raise ValueError("folder does not exist")
    if sys.platform == "win32":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def _experiment_seed_text(experiment: dict) -> None:
    config = experiment["baseline_config"]
    config["seed"] = str(config["seed"])


def _seed_list_text(data: dict) -> None:
    data["seeds"] = [str(seed) for seed in data["seeds"]]


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, store: DashboardStore, port: int = 0, *, folder_opener=open_folder):
        if not 0 <= port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        self.store, self.folder_opener = store, folder_opener
        self.token = secrets.token_urlsafe(32)
        self.creation = CreationJobs(store)
        self.recording = RecordingJobs(store)
        self.extraction = ExtractionJobs(store)
        self.reporting = ReportingJobs(store)
        self.robustness = RobustnessJobs(store)
        super().__init__(("127.0.0.1", port), DashboardHandler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.url = f"{self.origin}/#{self.token}"

    def server_close(self):
        super().server_close()
        self.creation.close()
        self.recording.close()
        self.extraction.close()
        self.reporting.close()
        self.robustness.close()


class DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardServer

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, format, *args):
        pass  # Do not log session tokens or locally stored experiment paths.

    def _send(self, status, body, content_type="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _trusted(self, *, session=False):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            self._send(403, {"error": "Open the local address printed by the dashboard command."})
            return False
        if self.headers.get("Origin") not in {None, self.server.origin}:
            self._send(403, {"error": "Requests must come from this local dashboard."})
            return False
        if session and not secrets.compare_digest(self.headers.get("X-Dashboard-Token", "").encode("utf-8"), self.server.token.encode("ascii")):
            self._send(403, {"error": "Reopen the complete dashboard address printed in your terminal."})
            return False
        return True

    def do_GET(self):
        path = urlsplit(self.path)
        if not self._trusted(session=path.path.startswith("/api/")):
            return
        if path.path in ASSETS:
            name, content_type = ASSETS[path.path]
            self._send(200, files("synthdfbench").joinpath("dashboard_assets", name).read_bytes(), content_type)
            return
        try:
            args = parse_qs(path.query)
            if path.path == "/api/experiments":
                value = self.server.store.list_experiments()
            elif path.path == "/api/creation-options":
                value = self.server.creation.options()
            elif path.path == "/api/creation":
                value = self.server.creation.latest()
            elif path.path == "/api/extraction-options":
                value = self.server.extraction.options(args.get("key", [""])[0], args.get("case_id", [""])[0])
            elif path.path == "/api/extraction":
                value = self.server.extraction.latest(args.get("request_id", [None])[0])
            elif path.path == "/api/recording-options":
                value = self.server.recording.options()
            elif path.path == "/api/recording":
                value = self.server.recording.latest(args.get("request_id", [None])[0])
            elif path.path == "/api/report-options":
                value = self.server.reporting.options(args.get("key", [""])[0])
            elif path.path == "/api/reporting":
                value = self.server.reporting.latest(args.get("request_id", [None])[0])
            elif path.path == "/api/robustness-options":
                value = self.server.robustness.options()
                for experiment in value["experiments"]:
                    if experiment["seed"] is not None:
                        experiment["seed"] = str(experiment["seed"])
            elif path.path == "/api/robustness-reporting":
                value = self.server.robustness.latest(args.get("request_id", [None])[0])
            elif path.path == "/api/robustness-reports":
                value = self.server.robustness.list_reports()
                for item in value["reports"]:
                    if item["counts"] is not None:
                        _seed_list_text(item["counts"])
            elif path.path == "/api/robustness-report":
                value = self.server.robustness.read_report(args.get("report", [""])[0])
                report = value["report"]
                _seed_list_text(value["counts"])
                _seed_list_text(report)
                for source in report["sources"]:
                    _experiment_seed_text(source["experiment"])
                for summary in report["summaries"]:
                    _seed_list_text(summary)
            elif path.path == "/api/experiment":
                value = self.server.store.load(args.get("key", [""])[0])
                _experiment_seed_text(value["experiment"])
                if value["report"] is not None:
                    _experiment_seed_text(value["report"]["experiment"])
            elif path.path == "/api/report":
                value = self.server.store.read_saved_report(args.get("key", [""])[0],
                    args.get("report", [""])[0]).model_dump(mode="json")
                _experiment_seed_text(value["experiment"])
            else:
                self._send(404, {"error": "Unknown dashboard page."})
                return
            self._send(200, value)
        except (OSError, ValueError, SynthDFBenchError) as error:
            self._send(400, {"error": str(error)})
        except Exception:
            logging.getLogger("synthdfbench.dashboard").exception("dashboard request failed")
            self._send(500, {"error": "The dashboard could not load this data. Check the terminal for details."})

    def do_POST(self):
        if not self._trusted(session=True):
            return
        if self.path not in {"/api/open-folder", "/api/create-experiment", "/api/record-run", "/api/generate-report",
                             "/api/generate-robustness-report", "/api/open-robustness-folder",
                             "/api/run-sqlite-extraction", "/api/prepare-extraction-recording",
                             "/api/open-extraction-folder"}:
            self._send(404, {"error": "Unknown dashboard action."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            limit = MAX_REQUEST_BYTES if self.path == "/api/record-run" else 65536
            if length <= 0 or length > limit or self.headers.get_content_type() != "application/json":
                raise ValueError(f"expected a JSON request no larger than {limit // 1024} KiB")
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("chunked requests are not supported")
            selection = json.loads(self.rfile.read(length))
            if self.path == "/api/run-sqlite-extraction":
                self._send(202, self.server.extraction.start(selection))
                return
            if self.path == "/api/prepare-extraction-recording":
                self._send(200, self.server.extraction.prepare_recording(selection))
                return
            if self.path == "/api/open-extraction-folder":
                folder = self.server.extraction.folder(selection)
                self.server.folder_opener(folder)
                self._send(200, {"opened": str(folder)})
                return
            if self.path == "/api/generate-robustness-report":
                self._send(202, self.server.robustness.start(selection))
                return
            if self.path == "/api/open-robustness-folder":
                if selection != {}:
                    raise ValueError("The combined report folder action accepts no filesystem paths.")
                folder = self.server.robustness.folder()
                self.server.folder_opener(folder)
                self._send(200, {"opened": str(folder)})
                return
            if self.path == "/api/generate-report":
                self._send(202, self.server.reporting.start(selection))
                return
            if self.path == "/api/record-run":
                self._send(202, self.server.recording.start(selection))
                return
            if self.path == "/api/create-experiment":
                self._send(202, self.server.creation.start(selection))
                return
            if not isinstance(selection, dict) or set(selection) - {"key", "target", "case_id"}:
                raise ValueError("invalid folder selection")
            if not all(isinstance(value, str) for value in selection.values()):
                raise ValueError("folder selections must be text")
            folder = self.server.store.folder(selection.get("key", ""), selection.get("target", ""),
                                               selection.get("case_id"))
            self.server.folder_opener(folder)
            self._send(200, {"opened": str(folder)})
        except (CreationConflict, RecordingConflict, ReportingConflict, RobustnessConflict, ExtractionConflict) as error:
            self._send(409, {"error": str(error)})
        except (OSError, ValueError, SynthDFBenchError) as error:
            self._send(400, {"error": str(error)})
        except Exception:
            logging.getLogger("synthdfbench.dashboard").exception("dashboard action failed")
            self._send(500, {"error": "The action could not finish. Check the displayed job status before submitting again."})


def run_dashboard(project_dir: Path, *, experiments_dir: Path | None = None,
                  results_dir: Path | None = None, port: int = 0, browser: bool = True) -> None:
    store = DashboardStore(project_dir, experiments_dir=experiments_dir, results_dir=results_dir)
    with DashboardServer(store, port) as server:
        print(f"Dashboard: {server.url}", flush=True)
        print("Keep this terminal running. Press Ctrl+C to stop the dashboard.", flush=True)
        if browser:
            try:
                if not webbrowser.open(server.url):
                    print("Open the dashboard address above in your browser.", flush=True)
            except webbrowser.Error:
                print("Open the dashboard address above in your browser.", flush=True)
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            print("Dashboard stopped.", flush=True)
