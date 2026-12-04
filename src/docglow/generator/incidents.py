"""Attach pre-computed test incidents to model payloads.

An external tool (for VT: a query over the Elementary ``elementary_test_results``
table) writes one JSON file mapping a dbt *test* ``unique_id`` to its incidents::

    {
        "generated_at": "2026-12-02T06:00:00Z",
        "tests": {
            "test.vantilburg_dwh.unique_stg_x_id": [
                {
                    "column_name": "id",
                    "status": "fail",
                    "first_failed_at": "2026-11-28",
                    "last_failed_at": "2026-12-01",
                    "days_failing": 4,
                    "resolved_at": null,
                    "message": "Got 3 results, configured to fail if != 0"
                }
            ]
        }
    }

An incident is a run of consecutive failing runs of one test; ``resolved_at``
is the first day the test passed again (``null`` while still open).  Incidents
are routed to models through each model's ``test_results`` (which come from the
dbt manifest), so singular tests that Elementary stores without a model still
land on the model they depend on.  Like sample data this is a static artifact:
the generated site needs no warehouse credentials.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_REQUIRED_KEYS = ("status", "first_failed_at", "last_failed_at", "days_failing")


def _valid_incident(incident: Any) -> bool:
    if not isinstance(incident, dict) or not all(k in incident for k in _REQUIRED_KEYS):
        return False
    return (
        incident["status"] in ("fail", "error", "warn")
        and isinstance(incident["first_failed_at"], str)
        and isinstance(incident["last_failed_at"], str)
        and isinstance(incident["days_failing"], int)
        and not isinstance(incident["days_failing"], bool)
    )


def _load_tests(path: Path) -> tuple[dict[str, Any], str | None] | None:
    if not path.is_file():
        logger.warning("Incidents file %s does not exist — skipping", path)
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("%s: cannot read incidents (%s) — skipping", path, e)
        return None
    tests = payload.get("tests") if isinstance(payload, dict) else None
    if not isinstance(tests, dict):
        logger.warning("%s: expected an object with a 'tests' map — skipping", path)
        return None
    generated_at = payload.get("generated_at")
    return tests, generated_at if isinstance(generated_at, str) else None


def attach_incidents(models: dict[str, dict[str, Any]], incidents_path: Path | None) -> None:
    """Attach ``incidents`` (list) and ``incidents_generated_at`` to each model in place.

    A model gets the key (possibly an empty list) as soon as it has at least one
    test, so the tab can say "no open incidents".  No-op when ``incidents_path``
    is ``None``.  Read / parse / shape errors are logged and skipped so the site
    still generates.
    """
    if incidents_path is None:
        return
    loaded = _load_tests(Path(incidents_path))
    if loaded is None:
        return
    tests, generated_at = loaded

    with_incidents = 0
    for model in models.values():
        test_results = model.get("test_results") or []
        if not test_results:
            continue
        incidents: list[dict[str, Any]] = []
        for test in test_results:
            found = tests.get(test.get("test_unique_id", ""), [])
            for incident in found if isinstance(found, list) else []:
                if _valid_incident(incident):
                    incidents.append(
                        {
                            **incident,
                            "test_name": test["test_name"],
                            "test_unique_id": test["test_unique_id"],
                        }
                    )
        # open first, then newest failure first (two stable sorts)
        incidents.sort(key=lambda i: i["last_failed_at"], reverse=True)
        incidents.sort(key=lambda i: i.get("resolved_at") is not None)
        model["incidents"] = incidents
        model["incidents_generated_at"] = generated_at
        with_incidents += bool(incidents)
    logger.info("Attached incidents to %d model(s) from %s", with_incidents, incidents_path)
