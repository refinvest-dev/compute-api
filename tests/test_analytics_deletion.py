"""ADR-105 C2: Analytics deletion transport, contract fit and worker release evidence."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from starlette.testclient import TestClient

from refinvest.api.dependencies.trading_analytics_deletion import analytics_deletion_repository
from refinvest.app.config import Settings, get_settings
from refinvest.app.main import app
from refinvest.application.analytics_deletion import (
    AnalyticsRuntimeAbsence,
    DeleteAnalyticsRuntime,
)
from refinvest.application.analytics_jobs import AnalyticsJobConflict

PATH = "/trading-review/analytics-runs/run-1/deletion"
HEADERS = {"X-Internal-Api-Key": "test-key"}
BODY = {"ledgerRevisionId": "revision-1", "deletionRequestId": "request-1", "deletionGeneration": 2}
CONTRACT = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "openapi/compute-api.yaml").read_text(encoding="utf-8")
)


def _client(store):
    app.dependency_overrides[get_settings] = lambda: Settings(internal_api_key="test-key")
    app.dependency_overrides[analytics_deletion_repository] = store
    return TestClient(app)


@pytest.mark.parametrize("absent", [False, True])
def test_pending_is_not_absence_and_all_correlation_fields_survive(absent):
    calls = []

    class Store:
        def purge(self, command):
            calls.append(command)
            return AnalyticsRuntimeAbsence(command, datetime.now(UTC) if absent else None)

    try:
        with _client(Store) as client:
            response = client.put(PATH, headers=HEADERS, json=BODY)
        assert response.status_code == 200
        body = response.json()
        assert body["state"] == ("ABSENT" if absent else "PENDING")
        assert (body["verifiedAbsentAt"] is not None) == absent
        assert body["retryAfterSeconds"] == (None if absent else 5)
        assert {key: body[key] for key in BODY} == BODY
        assert body["coreAnalysisRunId"] == "run-1"
        assert set(body) == {
            *BODY,
            "coreAnalysisRunId",
            "state",
            "verifiedAbsentAt",
            "retryAfterSeconds",
        }
        assert calls == [DeleteAnalyticsRuntime("run-1", "revision-1", "request-1", 2)]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "failure,code", [(AnalyticsJobConflict("private"), 409), (RuntimeError("private"), 503)]
)
def test_identity_conflict_and_dependency_failure_have_distinct_safe_results(failure, code):
    class Store:
        def purge(self, command):
            raise failure

    try:
        with _client(Store) as client:
            response = client.put(PATH, headers=HEADERS, json=BODY)
        assert response.status_code == code
        assert response.json()["retryable"] is (code == 503)
        assert "private" not in response.text
    finally:
        app.dependency_overrides.clear()


def test_mismatched_receipt_identity_is_never_reported_as_the_requested_deletion():
    class Store:
        def purge(self, command):
            other = DeleteAnalyticsRuntime(command.run_id, "other", command.request_id, 2)
            return AnalyticsRuntimeAbsence(other, datetime.now(UTC))

    try:
        with _client(Store) as client:
            assert client.put(PATH, headers=HEADERS, json=BODY).status_code == 503
    finally:
        app.dependency_overrides.clear()


def test_unauthorized_and_malformed_requests_cannot_reach_cleanup():
    class Store:
        def purge(self, command):
            raise AssertionError("Cleanup must not run")

    try:
        with _client(Store) as client:
            assert client.put(PATH, json=BODY).status_code == 401
            for invalid in (
                {**BODY, "deletionGeneration": 0},
                {**BODY, "deletionGeneration": True},
                {**BODY, "sourceDeletionGeneration": 0},
                {**BODY, "ledgerRevisionId": ""},
                {key: value for key, value in BODY.items() if key != "ledgerRevisionId"},
            ):
                assert client.put(PATH, headers=HEADERS, json=invalid).status_code == 400
            duplicate = '{"ledgerRevisionId":"a","ledgerRevisionId":"b"}'
            response = client.put(
                PATH,
                headers={**HEADERS, "Content-Type": "application/json"},
                content=duplicate,
            )
            assert response.status_code == 422
            long_run = "r" * 129
            assert (
                client.put(
                    f"/trading-review/analytics-runs/{long_run}/deletion",
                    headers=HEADERS,
                    json=BODY,
                ).status_code
                == 400
            )
    finally:
        app.dependency_overrides.clear()


def test_deletion_command_rejects_invalid_identity():
    with pytest.raises(ValueError):
        DeleteAnalyticsRuntime("run", "revision", "request", 0)
    with pytest.raises(ValueError):
        DeleteAnalyticsRuntime("run", "", "request", 1)
    with pytest.raises(ValueError):
        DeleteAnalyticsRuntime("r" * 129, "revision", "request", 1)


@pytest.mark.skipif(
    "/trading-review/analytics-runs/{coreAnalysisRunId}/deletion" not in CONTRACT["paths"],
    reason="Context snapshot has not synced the ADR-105 C2 operation yet.",
)
def test_operation_and_schemas_match_the_synced_contract():
    path = "/trading-review/analytics-runs/{coreAnalysisRunId}/deletion"
    expected = CONTRACT["paths"][path]["put"]
    generated = app.openapi()["paths"][path]["put"]
    assert generated["operationId"] == expected["operationId"] == "deleteTradingAnalyticsRuntime"
    assert "200" in generated["responses"]

    class Store:
        def purge(self, command):
            return AnalyticsRuntimeAbsence(command, None)

    def validator(name):
        return Draft202012Validator(
            {"$ref": f"#/components/schemas/{name}", "components": CONTRACT["components"]}
        )

    try:
        with _client(Store) as client:
            response = client.put(PATH, headers=HEADERS, json=BODY)
    finally:
        app.dependency_overrides.clear()
    validator("TradingAnalyticsRuntimeDeletionRequest").validate(BODY)
    validator("TradingAnalyticsRuntimeDeletionResponse").validate(response.json())
