"""Exercise the real HTTP server without a database or external APIs."""
from datetime import datetime, timezone
from decimal import Decimal
import threading
import requests
import pytest

from dashboard import DashboardServer
from src.web.runtime import PipelineRuntime
from src.web import queries


class FakeRuntime:
    def __init__(self):
        self.ready = threading.Event()
        self.ready.set()
        self.actions = []

    def snapshot(self):
        return {"phase": "ready", "logs": [], "steps": {}}

    def submit(self, action):
        if action not in PipelineRuntime.ACTIONS:
            raise ValueError("Unknown action")
        self.actions.append(action)
        return "queued"


@pytest.fixture
def api_server():
    runtime = FakeRuntime()
    server = DashboardServer(("127.0.0.1", 0), runtime)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port), runtime
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def test_static_and_health_routes_do_not_expose_local_files(api_server):
    base, _ = api_server
    page = requests.get(base + "/", timeout=5)
    assert page.status_code == 200
    assert "CitiScope" in page.text
    assert "/app.js" in page.text
    assert requests.get(base+"/api/health", timeout=5).json()["ok"]
    for path in ["/.env", "/db.py", "/%2e%2e/.env", "/secrets/gcs-key.json"]:
        assert requests.get(base+path, timeout=5).status_code == 404


def test_api_serializes_values_and_rejects_bad_filters(api_server, monkeypatch):
    base, _ = api_server
    monkeypatch.setattr(queries, "overview", lambda: {"value": Decimal("1.5"),
        "at": datetime(2026,12,5,tzinfo=timezone.utc)})
    result = requests.get(base+"/api/overview", timeout=5).json()
    assert result["value"] == 1.5
    assert result["at"].endswith("+00:00")
    for path in ["/api/live?state=DROP", "/api/live?page=invalid",
                 "/api/demand?day=7", "/api/demand?hour=24"]:
        assert requests.get(base+path, timeout=5).status_code == 400


def test_actions_require_same_origin_token_and_fixed_action(api_server):
    base, runtime = api_server
    assert requests.post(base+"/api/actions", json={"action":"stop-live"}, timeout=5).status_code == 403
    token = requests.get(base+"/api/status", timeout=5).json()["action_token"]
    headers = {"X-Action-Token":token, "Origin":base}
    result=requests.post(base+"/api/actions", json={"action":"refresh-live"}, headers=headers, timeout=5)
    assert result.status_code == 202
    assert runtime.actions == ["refresh-live"]
    assert requests.post(base+"/api/actions", json={"action":"arbitrary command"}, headers=headers, timeout=5).status_code == 400
    headers["Origin"] = "https://unrelated.example"
    assert requests.post(base+"/api/actions", json={"action":"stop-live"}, headers=headers, timeout=5).status_code == 403
    assert runtime.actions == ["refresh-live"]


def test_starting_database_returns_clear_pending_state(api_server):
    base, runtime = api_server
    runtime.ready.clear()
    response=requests.get(base+"/api/overview", timeout=5)
    assert response.status_code == 503
    assert "setup is in progress" in response.json()["error"]
    assert requests.get(base+"/api/health", timeout=5).status_code == 200


def test_failed_queries_do_not_return_connection_details(api_server, monkeypatch):
    import psycopg
    base, _ = api_server
    def fail():
        raise psycopg.OperationalError("private connection details")
    monkeypatch.setattr(queries, "overview", fail)
    response=requests.get(base+"/api/overview", timeout=5)
    assert response.status_code == 503
    assert "private connection details" not in response.text


def test_readiness_is_separate_from_liveness(api_server, monkeypatch):
    from src.web import monitoring
    base, _ = api_server
    monkeypatch.setattr(monitoring,"readiness",lambda initialized: {
        "database_up":False,"schema_ready":False,"ready":False})
    assert requests.get(base+"/api/health",timeout=5).status_code==200
    assert requests.get(base+"/api/ready",timeout=5).status_code==503
    monkeypatch.setattr(monitoring,"readiness",lambda initialized: {
        "database_up":True,"schema_ready":True,"ready":True})
    assert requests.get(base+"/api/ready",timeout=5).status_code==200


def test_metrics_remain_available_when_database_is_down(api_server, monkeypatch):
    from src.web import monitoring
    base, _ = api_server
    result=monitoring.evaluate({"phase":"ready","database_ready":True},
                              {"up":False,"schema_ready":False},None)
    monkeypatch.setattr(monitoring,"snapshot",lambda runtime:result)
    response=requests.get(base+"/metrics",timeout=5)
    assert response.status_code==200
    assert "text/plain" in response.headers["Content-Type"]
    assert "version=0.0.4" in response.headers["Content-Type"]
    assert "bikeshare_database_up 0.0" in response.text
    assert requests.get(base+"/api/monitoring",timeout=5).json()["status"]=="critical"
