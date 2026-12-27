"""Analytics input validation against what the Normalization producer actually publishes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from refinvest.application.analytics_input import AnalyticsInputFailure, adapt_inputs
from refinvest.application.normalization_payload import build_normalization_payload
from refinvest.contracts.analytics.identity import jcs_sha256
from refinvest.contracts.normalization.result_integrity import (
    RESULT_HASH_SPECIFICATION_V2,
    RESULT_SCHEMA_V2,
)
from refinvest.trading_review import normalize_and_reconstruct
from refinvest.trading_review.analytics import calculate_behavior_metrics
from refinvest.trading_review.analytics.model import ExposureValues, ReentryValues, utc
from tests.trading_review_support import (
    input_set_hash_for,
    normalization_identity_for,
    position_row,
    request_for,
    trade_row,
)

FIXTURES = Path(__file__).parent / "fixtures/trading_review"
VECTOR = json.loads(
    (FIXTURES / "analytics_protocol/v1/input-identity-v1.json").read_text(encoding="utf-8")
)


def _published_inputs(
    trades: list[list[str]], positions: list[list[str]]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Assemble the two artifacts from a V2 terminal result, one evidence reference per record."""
    source = request_for(trades, positions)
    identity = normalization_identity_for(source)
    versions: Any = identity["targetVersionSet"]
    now = datetime(2026, 1, 5, tzinfo=UTC)
    payload: dict[str, Any] = build_normalization_payload(
        normalize_and_reconstruct(source),
        job_id="job",
        core_logical_job_id="logical",
        core_import_session_id="session",
        core_normalization_run_id="run",
        attempt_token="attempt",
        deletion_generation=0,
        input_set_hash=input_set_hash_for(identity),
        hash_specification_version=str(identity["hashSpecificationVersion"]),
        target_version_set=versions,
        artifacts=source.artifacts,
        masking_key=b"synthetic-masking-key",
        created_at=now,
        terminal_at=now,
        instrument_terms=source.instruments,
        result_schema_version=RESULT_SCHEMA_V2,
        result_hash_specification_version=RESULT_HASH_SPECIFICATION_V2,
    )
    snapshots = {item["snapshotId"]: item for item in payload["sourceEvidenceSnapshots"]}
    records = payload["canonicalRecords"]
    manifest = payload["reconciliationManifest"]
    ledger_hash = manifest["canonicalRecordSetHash"]
    references = [
        {
            "recordId": record["recordId"],
            **{
                key: snapshots[record["sourceEvidenceSnapshotId"]][key]
                for key in ("snapshotId", "coreArtifactId", "sourceRowNumber", "sourceRowHash")
            },
        }
        for record in records
    ]
    ledger: dict[str, Any] = {
        "schemaVersion": "TRADING_ANALYTICS_LEDGER_INPUT_V1",
        "ledgerRevisionId": "revision",
        "ledgerContentHash": ledger_hash,
        "canonicalSchemaVersion": versions["normalizer"]["canonicalSchemaVersion"],
        "reviewUnitSchemaVersion": versions["reconstruction"]["reviewUnitSchemaVersion"],
        "instrumentDescriptors": [
            {
                "instrumentId": item.instrument_id,
                "venueSymbol": item.venue_symbol,
                "sourceSymbol": item.venue_symbol,
                "settlementAsset": item.settlement_asset,
                "quantityStep": item.quantity_step.source_lexeme,
                "priceTick": item.price_tick.source_lexeme,
                "contractMultiplier": item.contract_multiplier.source_lexeme,
                "settlementPrecision": item.settlement_precision,
                "instrumentTermsVersion": item.instrument_terms_version,
            }
            for item in source.instruments
        ],
        "canonicalRecords": records,
        "sourceEvidenceReferences": references,
        "reviewUnitEngineInputs": payload["analyticsInputSupplement"]["reviewUnitEngineInputs"],
    }
    request = _request_for(ledger, manifest)
    return request, ledger, manifest


def _request_for(ledger: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    manifest["manifestHash"] = jcs_sha256(
        {key: value for key, value in manifest.items() if key != "manifestHash"}
    )
    return {
        "ledgerRevisionId": ledger["ledgerRevisionId"],
        "inputIdentity": {
            "ledgerContentHash": ledger["ledgerContentHash"],
            "reconciliationManifest": {"manifestHash": manifest["manifestHash"]},
        },
        "capabilitySnapshot": manifest["capability"],
        "analysisConfig": VECTOR["analysisConfig"],
    }


OPENING = trade_row("1701", "BUY", "1", "10")
CLOSING = trade_row("1702", "SELL", "1", "11", "1", time="2026-01-02 10:05:01")
POSITIONS = [position_row("Long", "10", "11", "1", "1", "1")]


@pytest.mark.parametrize(
    ("trades", "snapshot_count"),
    [
        pytest.param([OPENING, CLOSING], 3, id="records-share-a-snapshot"),
        pytest.param([OPENING, OPENING, CLOSING], 4, id="deduplicated-row-is-unreferenced"),
    ],
)
def test_published_snapshot_count_is_accepted(trades: list[list[str]], snapshot_count: int) -> None:
    request, ledger, manifest = _published_inputs(trades, POSITIONS)
    references = ledger["sourceEvidenceReferences"]
    assert manifest["counts"]["sourceEvidenceSnapshotCount"] == snapshot_count
    assert len(references) == len(ledger["canonicalRecords"]) == 7
    assert len({item["snapshotId"] for item in references}) == 3

    episodes, records, instruments, config = adapt_inputs(request, ledger, manifest)
    metrics = calculate_behavior_metrics(
        episodes=episodes,
        canonical_records=records,
        instruments=instruments,
        analysis_config=config,
    )
    assert len(episodes) == 1
    assert len(metrics) == 3


def test_reentries_are_linked_from_the_published_allocation_order() -> None:
    """The manifest orders allocations by allocationId, so a closing one may come first."""
    count = 8
    trades, positions = [], []
    for index in range(count):
        opened, closed = (f"2026-01-02 1{index // 6}:{index % 6}{unit}:01" for unit in (0, 5))
        trades += [
            trade_row(str(1800 + 2 * index), "BUY", "1", "10", time=opened),
            trade_row(str(1801 + 2 * index), "SELL", "1", "9", "-1", time=closed),
        ]
        positions.append(
            position_row("Long", "10", "9", "1", "1", "-1", opened=opened, closed=closed)
        )
    request, ledger, manifest = _published_inputs(trades, positions)
    request["analysisConfig"] = {
        **request["analysisConfig"],
        "analysisPeriod": {
            "startInclusive": "2026-01-02T00:00:00Z",
            "endExclusive": "2026-01-03T00:00:00Z",
        },
    }

    episodes, records, instruments, config = adapt_inputs(request, ledger, manifest)
    # Both stored orders must be present, or this test would not cover the closing-first one.
    assert {item.allocations[0].action.value for item in episodes} == {"OPEN", "CLOSE"}

    reentry, exposure, _ = calculate_behavior_metrics(
        episodes=episodes,
        canonical_records=records,
        instruments=instruments,
        analysis_config=config,
    )
    assert isinstance(reentry.values, ReentryValues)
    assert isinstance(exposure.values, ExposureValues)
    # Each trade opens five minutes after the previous loss; the last loss has no later entry.
    # Counts alone do not show a skipped entry: a later one within the window takes its place.
    ordered = [item.episode_id for item in sorted(episodes, key=lambda item: utc(item.opened_at))]
    following = dict(zip(ordered, ordered[1:], strict=False))
    assert reentry.values.eligible_loss_count == count
    assert reentry.values.related_entry_count == count - 1
    assert {item.loss_id: item.related_entry_ids for item in reentry.relations} == {
        loss: (following[loss],) if loss in following else () for loss in ordered
    }
    assert {item.elapsed_microseconds for item in reentry.relations} == {300_000_000, None}
    assert exposure.values.pair_count == count - 1


@pytest.mark.parametrize("declared", [2, "3", None])
def test_snapshot_count_below_the_referenced_snapshots_is_refused(declared: object) -> None:
    _, ledger, manifest = _published_inputs([OPENING, CLOSING], POSITIONS)
    manifest["counts"]["sourceEvidenceSnapshotCount"] = declared
    with pytest.raises(AnalyticsInputFailure, match="INPUT_SCHEMA_UNSUPPORTED"):
        adapt_inputs(_request_for(ledger, manifest), ledger, manifest)


REGISTRY_NAMES = (
    "CANONICAL_TRADING_RECORD_V1",
    "FUTURES_POSITION_EPISODE_V1",
    "TRADING_RECONCILIATION_MANIFEST_V1",
)
VECTOR_NAMES = ("CANONICAL_V1", "REVIEW_UNIT_V1", "MANIFEST_V1")


def _named(
    canonical: object, review_unit: object, manifest_version: object
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    _, ledger, manifest = _published_inputs([OPENING, CLOSING], POSITIONS)
    ledger["canonicalSchemaVersion"] = canonical
    ledger["reviewUnitSchemaVersion"] = review_unit
    manifest["manifestVersion"] = manifest_version
    return _request_for(ledger, manifest), ledger, manifest


def test_producer_writes_the_registry_names() -> None:
    _, ledger, manifest = _published_inputs([OPENING, CLOSING], POSITIONS)
    assert (
        ledger["canonicalSchemaVersion"],
        ledger["reviewUnitSchemaVersion"],
        manifest["manifestVersion"],
    ) == REGISTRY_NAMES


@pytest.mark.parametrize("names", [REGISTRY_NAMES, VECTOR_NAMES], ids=["registry", "vector"])
def test_whole_schema_name_set_is_accepted(names: tuple[str, str, str]) -> None:
    episodes, records, _, _ = adapt_inputs(*_named(*names))
    assert (len(episodes), len(records)) == (1, 7)


@pytest.mark.parametrize(
    ("canonical", "review_unit"),
    [
        pytest.param(REGISTRY_NAMES[0], VECTOR_NAMES[1], id="mixed-sets"),
        pytest.param(VECTOR_NAMES[0], REGISTRY_NAMES[1], id="mixed-sets-reversed"),
        pytest.param(VECTOR_NAMES[0], "REVIEW_V1", id="unknown-name"),
        pytest.param([REGISTRY_NAMES[0]], REGISTRY_NAMES[1], id="not-a-string"),
    ],
)
def test_ledger_schema_names_outside_a_set_are_refused(
    canonical: object, review_unit: object
) -> None:
    with pytest.raises(AnalyticsInputFailure, match="VERSION_INCOMPATIBLE"):
        adapt_inputs(*_named(canonical, review_unit, REGISTRY_NAMES[2]))


@pytest.mark.parametrize(
    ("ledger_names", "manifest_version"),
    [
        pytest.param(REGISTRY_NAMES, VECTOR_NAMES[2], id="registry-ledger"),
        pytest.param(VECTOR_NAMES, REGISTRY_NAMES[2], id="vector-ledger"),
    ],
)
def test_manifest_version_of_the_other_set_is_refused(
    ledger_names: tuple[str, str, str], manifest_version: str
) -> None:
    with pytest.raises(AnalyticsInputFailure, match="INPUT_SCHEMA_UNSUPPORTED"):
        adapt_inputs(*_named(ledger_names[0], ledger_names[1], manifest_version))
