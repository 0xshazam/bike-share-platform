"""Own the collector and pipeline jobs inside the app container."""
import calendar
import copy
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from db import connect
from src.config import ROOT_DIR, RAW_DIR, GOOGLE_APPLICATION_CREDENTIALS
from src.web import queries

LOG = logging.getLogger(__name__)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class PipelineRuntime:
    ACTIONS = {"bootstrap", "weather", "sample", "full-month", "start-live", "stop-live", "refresh-live"}

    def __init__(self):
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.live_wake = threading.Event()
        self.jobs = queue.Queue(maxsize=1)
        self.children = set()
        self.collector = None
        self.collector_enabled = os.getenv("AUTO_COLLECT", "1") == "1"
        self.last_weather_attempt = time.monotonic()
        self.state = {
            "started_at": utc_now(), "phase": "starting", "database_ready": False,
            "collector_running": False, "collector_enabled": self.collector_enabled,
            "live_refreshing": False, "live_refreshed_at": None, "live_error": None,
            "job": None, "last_job": None,
            "counters": {"jobs_completed": 0, "jobs_failed": 0,
                         "live_refresh_failures": 0, "collector_starts": 0},
            "steps": {key: {"state": "pending", "detail": label} for key, label in [
                ("database", "Create Bronze, Silver and Gold"),
                ("history", "Prepare April trip sample"),
                ("weather", "Prepare historical weather and forecast"),
                ("transform", "Build usable records for the missions")]},
        }
        self.logs = deque(maxlen=180)

    def log(self, message, source="pipeline", level="info"):
        text = str(message).strip()
        password = os.getenv("DB_PASSWORD", "")
        if password:
            text = text.replace(password, "[redacted]")
        if "PRIVATE KEY" in text:
            text = "[sensitive log line omitted]"
        with self.lock:
            self.logs.append({"at": utc_now(), "source": source, "level": level, "message": text[:1500]})
        LOG.log(logging.ERROR if level == "error" else logging.INFO, "[%s] %s", source, text)

    def snapshot(self):
        with self.lock:
            result = copy.deepcopy(self.state)
            result["collector_running"] = self.collector is not None and self.collector.poll() is None
            result["collector_enabled"] = self.collector_enabled
            result["logs"] = list(self.logs)[-65:]
            result["credentials_configured"] = Path(GOOGLE_APPLICATION_CREDENTIALS).is_file()
            result["poll_seconds"] = 5
            result["live_interval_seconds"] = 60
            result["queued"] = not self.jobs.empty()
            return result

    def start(self):
        threading.Thread(target=self._worker, daemon=True, name="batch-worker").start()
        threading.Thread(target=self._live_loop, daemon=True, name="live-worker").start()
        if os.getenv("AUTO_BOOTSTRAP", "1") == "1":
            self.submit("bootstrap")

    def _launch(self, args):
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["GBFS_RAW_DIR"] = str(RAW_DIR / "gbfs")
        process = subprocess.Popen([sys.executable, *args], cwd=ROOT_DIR, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace", bufsize=1)
        with self.lock:
            self.children.add(process)
        return process

    def _read(self, process, source):
        try:
            for line in process.stdout:
                if line.strip():
                    self.log(line, source)
        finally:
            process.stdout.close()

    def run(self, args, source="pipeline"):
        if self.stop_event.is_set():
            raise RuntimeError("Application is stopping")
        process = self._launch(args)
        try:
            self._read(process, source)
            if process.wait():
                raise RuntimeError(f"{source} failed; see activity below")
        finally:
            with self.lock:
                self.children.discard(process)

    def _start_collector(self):
        with self.lock:
            if not self.collector_enabled or (self.collector is not None and self.collector.poll() is None):
                return
            if self.collector is not None:
                self.children.discard(self.collector)
            self.collector = self._launch(["collect_live.py"])
            process = self.collector
            self.state["counters"]["collector_starts"] += 1
        threading.Thread(target=self._read, args=(process, "collector"), daemon=True).start()
        self.log("Live collector started", "collector")

    def _stop_collector(self):
        with self.lock:
            self.collector_enabled = False
            process = self.collector
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        self.log("Live collection paused; existing data is preserved", "collector")

    def submit(self, action):
        if action not in self.ACTIONS:
            raise ValueError("Unknown action")
        if action == "start-live":
            with self.lock:
                self.collector_enabled = True
            self.live_wake.set()
            return "Live collection enabled"
        if action == "stop-live":
            self._stop_collector()
            return "Live collection paused"
        if action == "refresh-live":
            if not self.ready.is_set():
                raise RuntimeError("Database setup is still running")
            self.live_wake.set()
            return "Live database refresh requested"
        with self.lock:
            if self.state["job"] is not None or not self.jobs.empty():
                raise RuntimeError("A batch job is already running; live updates continue independently")
            self.jobs.put_nowait(action)
        return "Job queued"

    def _stage(self, name, detail, callback):
        with self.lock:
            self.state["steps"][name] = {"state": "running", "detail": detail}
        self.log(detail)
        try:
            callback()
        except Exception as exc:
            with self.lock:
                self.state["steps"][name] = {"state": "error", "detail": str(exc)}
            self.log(str(exc), level="error")
            return False
        with self.lock:
            self.state["steps"][name] = {"state": "done", "detail": detail}
        queries.invalidate()
        return True

    def _month(self):
        value = os.getenv("BOOTSTRAP_MONTH", "202604")
        if len(value) != 6 or not value.isdigit():
            raise ValueError("BOOTSTRAP_MONTH must be YYYYMM")
        year, month = int(value[:4]), int(value[4:])
        start = date(year, month, 1)
        return value, start, start + timedelta(days=calendar.monthrange(year, month)[1])

    def _history(self, full=False):
        month, _, _ = self._month()
        if not list((RAW_DIR / "trips").rglob(month + "*.zip")):
            if not Path(GOOGLE_APPLICATION_CREDENTIALS).is_file():
                raise RuntimeError("Team GCS key is missing. Configure the key, then retry initialization.")
            self.run(["-m", "src.ingestion.gcs_downloader", "--months", month], "history download")
        else:
            self.log("Using the saved trip ZIP; no duplicate download")
        args = ["-m", "src.bronze.loader", "--source", "trips"]
        if not full:
            args += ["--limit-parts", os.getenv("BOOTSTRAP_PARTS", "1")]
        self.run(args, "history load")

    def _weather(self, force=False):
        _, start, end = self._month()
        with connect() as conn:
            archive_present = conn.execute("""SELECT EXISTS(SELECT 1 FROM bronze.weather_raw
                WHERE source_type='archive' AND start_date<=%s AND end_date>=%s)""", (start, end)).fetchone()[0]
            forecast_fresh = conn.execute("""SELECT EXISTS(SELECT 1 FROM bronze.weather_raw
                WHERE source_type='forecast' AND fetched_at_utc>NOW()-INTERVAL '1 hour')""").fetchone()[0]
        if not archive_present:
            self.run(["-m", "src.ingestion.weather_fetcher", "--start-date", str(start), "--end-date", str(end)], "weather fetch")
        elif force or not forecast_fresh:
            self.run(["-m", "src.ingestion.weather_fetcher", "--forecast-only"], "weather fetch")
        else:
            self.log("Saved historical weather and recent forecast are available")
        self.run(["-m", "src.bronze.loader", "--source", "weather"], "weather load")
        self.last_weather_attempt = time.monotonic()

    def _bootstrap(self):
        if not self._stage("database", "Create Bronze / Silver tables and Gold views",
                           lambda: self.run(["main.py", "init-db"], "database setup")):
            raise RuntimeError("Database initialization failed")
        self.ready.set()
        with self.lock:
            self.state["database_ready"] = True
        self.live_wake.set()
        history_ok = self._stage("history", "Load the configured trip sample", self._history)
        weather_ok = self._stage("weather", "Prepare matching weather and current forecast", self._weather)
        transform_ok = self._stage("transform", "Transform history and weather into Silver",
                                  lambda: self.run(["main.py", "transform-batch"], "batch transform"))
        return history_ok and weather_ok and transform_ok

    def _worker(self):
        while not self.stop_event.is_set():
            try:
                action = self.jobs.get(timeout=1)
            except queue.Empty:
                continue
            with self.lock:
                self.state["job"] = {"action": action, "started_at": utc_now()}
                self.state["phase"] = "initializing" if action == "bootstrap" else "updating"
            ok = True
            try:
                if action == "bootstrap":
                    ok = self._bootstrap()
                else:
                    if not self.ready.is_set():
                        raise RuntimeError("Initialize the database first")
                    if action in ("sample", "full-month"):
                        ok = self._stage("history", "Load full month" if action == "full-month" else "Load the trip sample",
                                         lambda: self._history(full=action == "full-month"))
                    elif action == "weather":
                        ok = self._stage("weather", "Refresh the forecast", lambda: self._weather(force=True))
                    if ok:
                        ok = self._stage("transform", "Transform newly loaded batch records",
                                         lambda: self.run(["main.py", "transform-batch"], "batch transform"))
                self.log("Job complete" if ok else "Job finished with issues; see the failed step", action,
                         "info" if ok else "error")
            except Exception as exc:
                ok = False
                self.log(str(exc), action, "error")
            finally:
                with self.lock:
                    self.state["last_job"] = {**self.state["job"], "finished_at": utc_now(),
                                              "result": "done" if ok else "error"}
                    self.state["job"] = None
                    self.state["phase"] = "ready" if ok else "attention"
                    self.state["counters"]["jobs_completed" if ok else "jobs_failed"] += 1
                self.jobs.task_done()

    def _live_loop(self):
        next_refresh = 0
        next_collector_check = 0
        while not self.stop_event.is_set():
            now = time.monotonic()
            if now >= next_collector_check:
                try:
                    self._start_collector()
                except Exception as exc:
                    self.log(str(exc), "collector", "error")
                next_collector_check = now + 10
            requested = self.live_wake.is_set()
            if self.ready.is_set() and (requested or (self.collector_enabled and now >= next_refresh)):
                self.live_wake.clear()
                with self.lock:
                    self.state["live_refreshing"] = True
                try:
                    self.run(["main.py", "refresh-live"], "live refresh")
                    with connect() as conn:
                        present = conn.execute("SELECT EXISTS(SELECT 1 FROM silver.station_status)").fetchone()[0]
                    with self.lock:
                        self.state["live_refreshed_at"] = utc_now()
                        self.state["live_error"] = None
                    queries.invalidate(live_only=True)
                    next_refresh = time.monotonic() + (60 if present else 5)
                except Exception as exc:
                    with self.lock:
                        self.state["live_error"] = str(exc)
                        self.state["counters"]["live_refresh_failures"] += 1
                    self.log(str(exc), "live refresh", "error")
                    next_refresh = time.monotonic() + 15
                finally:
                    with self.lock:
                        self.state["live_refreshing"] = False
            if self.ready.is_set() and now - self.last_weather_attempt > 3600 and self.snapshot()["phase"] == "ready":
                self.last_weather_attempt = now
                try:
                    self.submit("weather")
                except RuntimeError:
                    pass
            self.stop_event.wait(1)

    def shutdown(self):
        self.stop_event.set()
        with self.lock:
            self.collector_enabled = False
            processes = list(self.children)
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
