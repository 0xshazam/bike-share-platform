"""Alert semantics, metrics and readiness checks; no production outage required."""
from datetime import datetime, timedelta, timezone
import threading
import pytest
import psycopg
from src.web import monitoring
from src.web.runtime import PipelineRuntime

NOW = datetime(2026,12,5,14,tzinfo=timezone.utc)


def runtime(**changes):
    return {"phase":"ready","database_ready":True,"collector_enabled":True,
            "collector_running":True,"started_at":(NOW-timedelta(hours=1)).isoformat(),
            "last_job":None,"counters":{"jobs_completed":2,"jobs_failed":1}, **changes}


def probe(**changes):
    return {"up":True,"schema_ready":True,"bronze_at":NOW-timedelta(seconds=20),
            "live_at":NOW-timedelta(seconds=40),"forecast_at":NOW-timedelta(minutes=30),
            "accepted":1000,"quarantined":1,"pending":0, **changes}


def report(state=None, db=None, archive=None):
    return monitoring.evaluate(state or runtime(), db or probe(),
                               archive or NOW-timedelta(seconds=15), NOW)


def codes(result):
    return {item["code"] for item in result["alerts"]}


def test_healthy_pipeline_has_no_alerts():
    result=report()
    assert result["status"]=="healthy"
    assert result["alerts"]==[]
    assert result["loader_lag_seconds"]==25


def test_running_application_and_collector_can_still_have_stale_data():
    old=NOW-timedelta(minutes=6)
    result=report(db=probe(live_at=old,bronze_at=old),archive=old)
    assert result["status"]=="critical"
    assert {"ARCHIVE_STALE","LIVE_STALE"} <= codes(result)
    assert result["collector_running"]


def test_loader_lag_is_separate_from_missing_source():
    result=report(db=probe(live_at=NOW-timedelta(seconds=150)))
    assert result["status"]=="warning"
    assert "LOADER_LAG" in codes(result)
    assert "ARCHIVE_STALE" not in codes(result)


def test_paused_collection_is_not_an_unexpected_crash():
    result=report(state=runtime(collector_enabled=False,collector_running=False))
    assert result["status"]=="paused"
    assert "COLLECTION_PAUSED" in codes(result)
    assert "COLLECTOR_STOPPED" not in codes(result)


def test_missing_collector_and_unavailable_database_are_visible():
    assert "COLLECTOR_STOPPED" in codes(report(state=runtime(collector_running=False)))
    result=report(db={"up":False,"schema_ready":False})
    assert result["status"]=="critical"
    assert "DATABASE_UNAVAILABLE" in codes(result)


def test_initialization_does_not_claim_schema_ready():
    state=runtime(phase="initializing",database_ready=False)
    result=report(state=state,db={"up":True,"schema_ready":False})
    assert result["status"]=="initializing"
    assert codes(result)=={"SCHEMA_NOT_READY"}


def test_forecast_backlog_quality_and_failed_job_rules():
    result=report(state=runtime(last_job={"result":"error"}),
                  db=probe(forecast_at=NOW-timedelta(hours=3),accepted=90,quarantined=10,pending=50))
    assert {"FORECAST_LATE","QUARANTINE_SHARE","PENDING_TRIPS","LAST_JOB_FAILED"} <= codes(result)
    assert result["quarantine_percent"]==10


def test_metrics_have_types_newline_and_no_missing_age_as_fake_zero():
    text=monitoring.metrics(report())
    assert '# TYPE bikeshare_database_up gauge' in text
    assert 'bikeshare_database_up 1.0' in text
    assert '# TYPE bikeshare_batch_jobs_failed_total counter' in text
    assert 'bikeshare_batch_jobs_failed_total 1.0' in text
    assert text.endswith("\n")
    missing=monitoring.metrics(report(db={"up":False,"schema_ready":False}))
    assert "bikeshare_live_age_seconds " not in missing
    assert 'bikeshare_database_up 0.0' in missing


def test_database_failure_does_not_expose_exception_details(monkeypatch):
    def fail(**kwargs):
        raise psycopg.OperationalError("secret connection material")
    monkeypatch.setattr(monitoring,"connect",fail)
    monkeypatch.setattr(monitoring,"_CACHE",None)
    result=monitoring.database_probe()
    assert result=={"up":False,"schema_ready":False}
    assert "secret" not in str(result)
    assert not monitoring.readiness(True)["ready"]


@pytest.mark.parametrize("failed", [False,True])
def test_batch_counters_record_actual_job_outcome(monkeypatch,failed):
    app=PipelineRuntime()
    app.ready.set()
    def weather():
        if failed:
            raise RuntimeError("simulated weather failure")
    def log(message,source="pipeline",level="info"):
        if message.startswith("Job "):
            app.stop_event.set()
    monkeypatch.setattr(app,"_weather",lambda **kwargs: weather())
    monkeypatch.setattr(app,"run",lambda *args: None)
    monkeypatch.setattr(app,"log",log)
    app.submit("weather")
    app._worker()
    assert app.state["counters"]["jobs_failed"]==int(failed)
    assert app.state["counters"]["jobs_completed"]==int(not failed)
