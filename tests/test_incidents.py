"""Tests for attaching Elementary-style test incidents to models."""

from __future__ import annotations

import json
from pathlib import Path

from docglow.generator.incidents import attach_incidents


def _incident(**overrides):
    base = {
        "status": "fail",
        "first_failed_at": "2026-11-28",
        "last_failed_at": "2026-12-01",
        "days_failing": 4,
        "resolved_at": None,
    }
    return {**base, **overrides}


def _write(tmp_path: Path, tests: dict) -> Path:
    path = tmp_path / "incidents.json"
    path.write_text(json.dumps({"generated_at": "2026-12-02T06:00:00Z", "tests": tests}))
    return path


def _models():
    return {
        "model.p.a": {"test_results": [{"test_unique_id": "test.p.t1", "test_name": "t1"}]},
        "model.p.b": {"test_results": [{"test_unique_id": "test.p.t2", "test_name": "t2"}]},
        "model.p.c": {"test_results": []},
    }


def test_incidents_are_routed_to_the_model_that_owns_the_test(tmp_path):
    models = _models()
    attach_incidents(models, _write(tmp_path, {"test.p.t1": [_incident()]}))

    assert models["model.p.a"]["incidents"][0]["test_name"] == "t1"
    assert models["model.p.a"]["incidents_generated_at"] == "2026-12-02T06:00:00Z"
    assert models["model.p.b"]["incidents"] == []
    assert "incidents" not in models["model.p.c"]


def test_open_incidents_sort_before_resolved(tmp_path):
    models = {
        "model.p.a": {
            "test_results": [
                {"test_unique_id": "test.p.t1", "test_name": "t1"},
                {"test_unique_id": "test.p.t2", "test_name": "t2"},
            ]
        }
    }
    tests = {
        "test.p.t1": [_incident(last_failed_at="2026-12-02", resolved_at="2026-12-03")],
        "test.p.t2": [_incident(last_failed_at="2026-11-01")],
    }
    attach_incidents(models, _write(tmp_path, tests))

    assert [i["test_name"] for i in models["model.p.a"]["incidents"]] == ["t2", "t1"]


def test_malformed_incident_is_dropped_and_missing_file_is_a_noop(tmp_path):
    models = _models()
    attach_incidents(models, _write(tmp_path, {"test.p.t1": [{"status": "fail"}]}))
    assert models["model.p.a"]["incidents"] == []

    untouched = _models()
    attach_incidents(untouched, tmp_path / "nope.json")
    attach_incidents(untouched, None)
    assert all("incidents" not in m for m in untouched.values())


def test_invalid_values_are_skipped_not_fatal(tmp_path):
    from docglow.generator.incidents import attach_incidents

    good = {
        "status": "fail",
        "first_failed_at": "2026-12-01",
        "last_failed_at": "2026-12-02",
        "days_failing": 2,
    }
    bad = {**good, "last_failed_at": None}
    f = tmp_path / "i.json"
    f.write_text(json.dumps({"generated_at": 5, "tests": {"t1": [good, bad]}}))
    models = {"m": {"test_results": [{"test_unique_id": "t1", "test_name": "n"}]}}
    attach_incidents(models, f)
    assert len(models["m"]["incidents"]) == 1
    assert models["m"]["incidents_generated_at"] is None
