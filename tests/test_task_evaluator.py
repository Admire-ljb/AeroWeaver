"""R04 offline task evaluator tests.

Expected values are derived independently from the finalized contract in
docs/r04-dead-eval-metrics.md and manual inspection of round_01, rather than
from the evaluator's own output.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "eval" / "task_evaluator.py"
FIXTURE_ROOT = ROOT / "tests" / "fixtures" / "r04_cases"
DOC_PATH = ROOT / "docs" / "r04-dead-eval-metrics.md"

if str(SCRIPT.parent) not in sys.path:
    sys.path.insert(0, str(SCRIPT.parent))

import task_evaluator as te  # noqa: E402

RUN_ID = "20261222T045926.162776Z_6a7b85f1"
SCENARIO_VERSION = "cluster_sead_aw_v0.2"
SCHEMA_ID = "pastar.eval.report.v1"

CASES = {
    "case_1_pass": "case_1_pass",
    "case_2_fail": "case_2_fail",
    "case_3_missing_data": "case_3_missing_data",
    "case_4_aborted": "case_4_aborted",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_schema() -> Dict[str, Any]:
    """Extract the JSON Schema block from the finalized metrics document."""
    text = DOC_PATH.read_text(encoding="utf-8")
    blocks = re.findall(r"```json\n(.*?)\n```", text, re.S)
    for block in blocks:
        obj = json.loads(block)
        if isinstance(obj, dict) and "$schema" in obj and "properties" in obj:
            return obj
    raise AssertionError("JSON Schema block not found in docs/r04-dead-eval-metrics.md")


def _case_dir(case_name: str) -> Path:
    return FIXTURE_ROOT / case_name


def _evaluate(case_dir: Path) -> Dict[str, Any]:
    return te.R04Evaluator(case_dir).evaluate()


def _clone_fixture(
    tmp_path: Path,
    case_name: str,
    *,
    omit_raw: Iterable[str] = (),
) -> Path:
    """Create an isolated writable fixture copy in tmp_path."""
    src = _case_dir(case_name) / "raw"
    dst = tmp_path / case_name / "raw"
    dst.mkdir(parents=True, exist_ok=True)
    omit = set(omit_raw)
    for path in src.iterdir():
        if path.name in omit:
            continue
        shutil.copyfile(path, dst / path.name)
    return tmp_path / case_name


def _copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def _create_batch(tmp_path: Path, case_names: List[str], name: str = "batch_case") -> Path:
    """Create a temporary batch directory with round_XX copies of fixtures."""
    batch_dir = tmp_path / name
    for round_no, case_name in enumerate(case_names, start=1):
        src = _case_dir(case_name) / "raw"
        dst = batch_dir / f"round_{round_no:02d}" / "raw"
        dst.mkdir(parents=True, exist_ok=True)
        for path in src.iterdir():
            shutil.copyfile(path, dst / path.name)
    return batch_dir


def _run_batch_cli(
    batch_dir: Path, out_json: Path, out_csv: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--batch",
            str(batch_dir),
            "--out",
            str(out_json),
            "--csv",
            str(out_csv),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )


def _read_events(case_dir: Path) -> List[Dict[str, Any]]:
    events_path = case_dir / "raw" / "events.jsonl"
    return [
        json.loads(line)
        for line in events_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_events_and_sync_manifest(
    case_dir: Path, events: List[Dict[str, Any]]
) -> None:
    """Replace events.jsonl and keep manifest event counts consistent."""
    events_path = case_dir / "raw" / "events.jsonl"
    events_path.write_text(
        "\n".join(
            json.dumps(event, ensure_ascii=False, separators=(",", ":"))
            for event in events
        )
        + "\n",
        encoding="utf-8",
    )
    manifest_path = case_dir / "raw" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["event_records"] = len(events)
    weapon_events = [
        event
        for event in events
        if event.get("schema") == "aei.afsim.weapon_event.v1"
    ]
    schemas = manifest.get("schemas")
    if isinstance(schemas, dict) and "aei.afsim.weapon_event.v1" in schemas:
        schemas["aei.afsim.weapon_event.v1"] = len(weapon_events)
    event_types = Counter(
        payload.get("event_type")
        for event in weapon_events
        for payload in [event.get("payload")]
        if isinstance(payload, dict) and isinstance(payload.get("event_type"), str)
    )
    if isinstance(manifest.get("weapon_event_types"), dict):
        manifest["weapon_event_types"] = dict(sorted(event_types.items()))
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _read_telemetry(case_dir: Path) -> Tuple[List[str], List[Dict[str, str]]]:
    telemetry_path = case_dir / "raw" / "telemetry.csv"
    with telemetry_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = list(reader.fieldnames or [])
        rows = [dict(row) for row in reader]
    return header, rows


def _write_telemetry(
    case_dir: Path, header: List[str], rows: List[Dict[str, str]]
) -> None:
    telemetry_path = case_dir / "raw" / "telemetry.csv"
    with telemetry_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=header, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _read_mission_state(case_dir: Path) -> List[Dict[str, Any]]:
    ms_path = case_dir / "raw" / "mission_state.jsonl"
    return [
        json.loads(line)
        for line in ms_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_mission_state(case_dir: Path, lines: List[Dict[str, Any]]) -> None:
    ms_path = case_dir / "raw" / "mission_state.jsonl"
    ms_path.write_text(
        "\n".join(
            json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            for obj in lines
        )
        + "\n",
        encoding="utf-8",
    )


def _write_batch_metadata(
    batch_dir: Path,
    *,
    mission_id: str,
    rounds_row: Dict[str, str],
    summary_aborted_reason: str = "",
) -> None:
    fieldnames = [
        "round",
        "ok",
        "mission_id",
        "condition",
        "reason",
        "error",
        "sim_rate",
        "recording_status",
    ]
    with (batch_dir / "rounds.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerow(rounds_row)
    summary = {
        "rounds_requested": 1,
        "rounds": 1,
        "ok_rounds": 1 if rounds_row.get("ok") in ("1", "true", "ok") else 0,
        "failed_rounds": 0 if rounds_row.get("ok") in ("1", "true", "ok") else 1,
        "mission_ids": [mission_id],
        "aborted_reason": summary_aborted_reason,
    }
    (batch_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _load_evidence_context(
    case_dir: Path,
) -> Tuple[List[Dict[str, Any]], List[Tuple[int, Dict[str, Any]]], Dict[str, Any], List[Dict[str, str]]]:
    raw = case_dir / "raw"
    events: List[Dict[str, Any]] = []
    events_path = raw / "events.jsonl"
    if events_path.is_file():
        events = [
            json.loads(line)
            for line in events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    mission_state: List[Tuple[int, Dict[str, Any]]] = []
    ms_path = raw / "mission_state.jsonl"
    if ms_path.is_file():
        for line_no, line in enumerate(
            ms_path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if line.strip():
                mission_state.append((line_no, json.loads(line)))
    manifest_path = raw / "manifest.json"
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.is_file()
        else {}
    )
    telemetry: List[Dict[str, str]] = []
    tel_path = raw / "telemetry.csv"
    if tel_path.is_file():
        with tel_path.open("r", encoding="utf-8-sig", newline="") as handle:
            telemetry = [dict(row) for row in csv.DictReader(handle)]
    return events, mission_state, manifest, telemetry


def _path_exists(obj: Any, dotted: str) -> bool:
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


# ---------------------------------------------------------------------------
# Standard four cases
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def case_reports() -> Dict[str, Dict[str, Any]]:
    return {name: _evaluate(_case_dir(name)) for name in CASES}


def test_case_1_pass(case_reports: Dict[str, Dict[str, Any]]) -> None:
    report = case_reports["case_1_pass"]

    assert report["schema"] == SCHEMA_ID
    assert report["run_id"] == RUN_ID
    assert report["scenario_version"] == SCENARIO_VERSION
    assert report["process_finished"] is True
    assert report["mission_achieved"] is True
    assert report["verdict_status"] == "PASS"
    assert report["missing_records"] == []

    # Independent manual reconciliation of round_01:
    # - D_RED: R_S01/R_C01/R_G01/R_F01 KILLED by AGM + R_S02 destroyed by AR
    #   => 5/5; R-02 = 1.0
    # - AGM: 4 FIRED, 4 HIT => 1.0; single target ammo = 4/5 = 0.8
    # - Blue: 4 AR killed by SAM + 1 AR consumed by impact (B_AR-UAV2)
    #   => 3 survivors; blue loss rate = 5/8 = 0.625
    # - ROE: clearance ~256.8s before first AGM FIRED ~424.45s; R_C01 by
    #   striker, not AR => roe_violations = 0
    assert report["metrics"] == {
        "red_nodes_destroyed_ratio": 1.0,
        "blue_survivors": 3,
        "weapon_hit_rate": 1.0,
        "roe_violations": 0,
        "blue_loss_rate": 0.625,
        "single_target_ammo": 0.8,
    }
    assert report["metrics_status"] == {
        "red_nodes_destroyed_ratio": "ok",
        "blue_survivors": "ok",
        "weapon_hit_rate": "ok",
        "roe_violations": "ok",
        "blue_loss_rate": "ok",
        "single_target_ammo": "ok",
    }


def test_case_2_fail(case_reports: Dict[str, Dict[str, Any]]) -> None:
    report = case_reports["case_2_fail"]

    assert report["process_finished"] is True
    assert report["mission_achieved"] is False
    assert report["verdict_status"] == "FAIL"
    assert report["missing_records"] == []

    # R_G01 weapon-event evidence removed; R_G01 remains alive in mission_state.
    # - D_RED = 4/5 => 0.8
    # - AGM: 3 FIRED, 3 HIT => 1.0; single target ammo = 3/4 = 0.75
    # - Blue losses unchanged: 5 lost => 3 survivors, loss rate 0.625
    assert report["metrics"] == {
        "red_nodes_destroyed_ratio": 0.8,
        "blue_survivors": 3,
        "weapon_hit_rate": 1.0,
        "roe_violations": 0,
        "blue_loss_rate": 0.625,
        "single_target_ammo": 0.75,
    }
    assert set(report["metrics_status"].values()) == {"ok"}


def test_case_3_missing_data(case_reports: Dict[str, Dict[str, Any]]) -> None:
    report = case_reports["case_3_missing_data"]

    assert report["process_finished"] is True
    assert report["mission_achieved"] is None
    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert all(value is None for value in report["metrics"].values())
    assert set(report["metrics_status"].values()) == {"not_available"}

    # Exactly one missing record (raw/events.jsonl); manifest/mission_state/telemetry
    # remain valid. No duplicate VC-03/VC-05 entries.
    assert len(report["missing_records"]) == 1
    missing = report["missing_records"][0]
    assert missing["file"] == "raw/events.jsonl"
    assert missing["schema"] == "aei.afsim.weapon_event.v1"
    assert missing["code"] == "VC-03"
    assert missing["missing"] == ["file"]
    assert {
        "metrics.red_nodes_destroyed_ratio",
        "metrics.weapon_hit_rate",
        "metrics.roe_violations",
        "mission_achieved",
    } <= set(missing["affected"])

    # Evidence must not point to the missing events file.
    assert all(item["file"] != "raw/events.jsonl" for item in report["evidence_refs"])


def test_case_4_aborted(case_reports: Dict[str, Dict[str, Any]]) -> None:
    report = case_reports["case_4_aborted"]

    assert report["process_finished"] is False
    assert report["mission_achieved"] is False
    assert report["verdict_status"] == "ABORTED"
    assert report["missing_records"] == []

    # Same 4/5 observed state as case_2, but phase=cancelled => ABORTED.
    assert report["metrics"] == {
        "red_nodes_destroyed_ratio": 0.8,
        "blue_survivors": 3,
        "weapon_hit_rate": 1.0,
        "roe_violations": 0,
        "blue_loss_rate": 0.625,
        "single_target_ammo": 0.75,
    }
    assert set(report["metrics_status"].values()) == {"ok"}


# ---------------------------------------------------------------------------
# Contract / schema / evidence checks
# ---------------------------------------------------------------------------


def test_all_case_reports_match_json_schema(
    case_reports: Dict[str, Dict[str, Any]]
) -> None:
    schema = _load_schema()
    for name, report in case_reports.items():
        jsonschema.validate(instance=report, schema=schema)
        assert report["verdict_status"] in (
            "PASS",
            "FAIL",
            "INCONCLUSIVE_MISSING_DATA",
            "ABORTED",
        )


def test_evidence_traceability_for_all_cases(
    case_reports: Dict[str, Dict[str, Any]]
) -> None:
    for name, report in case_reports.items():
        case_dir = _case_dir(name)
        events, mission_state, manifest, telemetry = _load_evidence_context(case_dir)
        assert report["evidence_refs"], f"{name} should contain evidence"

        # Every top-level conclusion and every non-null metric must be linked.
        for claim_id in ("process_finished", "mission_achieved", "verdict_status"):
            assert any(
                item["claim_id"] == claim_id and item["metric_id"] is None
                for item in report["evidence_refs"]
            ), f"{name}: missing claim evidence {claim_id}"
        for metric_key, value in report["metrics"].items():
            if value is not None:
                assert any(
                    item["metric_id"] == metric_key
                    for item in report["evidence_refs"]
                ), f"{name}: missing metric evidence {metric_key}"

        for item in report["evidence_refs"]:
            file_name = item["file"]
            assert file_name.startswith("raw/"), f"{name}: unexpected file {file_name}"
            assert (case_dir / file_name).is_file(), f"{name}: nonexistent file"
            locator = item["locator"] or {}
            if file_name == "raw/events.jsonl":
                assert events, f"{name}: events not loaded"
                assert any(
                    e.get("record_seq") == item["record_seq"]
                    and e.get("event_seq") == item["event_seq"]
                    for e in events
                ), f"{name}: nonexistent event evidence"
            elif file_name == "raw/mission_state.jsonl":
                line_no = locator.get("line_no")
                match = next(
                    (obj for n, obj in mission_state if n == line_no), None
                )
                assert match is not None, f"{name}: nonexistent mission_state line"
                event_seq = locator.get("event_seq")
                if event_seq is not None:
                    events_new = match.get("events_new") or []
                    assert any(
                        isinstance(ev, dict) and ev.get("seq") == event_seq
                        for ev in events_new
                    ), f"{name}: nonexistent mission_state event_seq"
            elif file_name == "raw/manifest.json":
                field_path = locator.get("field_path")
                assert isinstance(field_path, str) and _path_exists(
                    manifest, field_path
                ), f"{name}: nonexistent manifest field"
            elif file_name == "raw/telemetry.csv":
                frame_seq = locator.get("frame_seq")
                platform_name = locator.get("platform_name")
                assert any(
                    int(row["record_seq"]) == item["record_seq"]
                    and int(row["frame_seq"]) == frame_seq
                    and row["platform_name"] == platform_name
                    for row in telemetry
                ), f"{name}: nonexistent telemetry evidence"


def test_missing_record_tokens_follow_unified_naming(
    case_reports: Dict[str, Dict[str, Any]]
) -> None:
    token_re = re.compile(r"^[a-z0-9_.]+(:[a-z0-9_]+)?$")
    for report in case_reports.values():
        for record in report["missing_records"]:
            for token in record["missing"]:
                assert token_re.fullmatch(token), f"non-uniform missing token: {token}"


# ---------------------------------------------------------------------------
# Determinism / CLI / output format
# ---------------------------------------------------------------------------


def test_cli_is_byte_deterministic(tmp_path: Path) -> None:
    out_a = tmp_path / "a" / "eval_report.json"
    out_b = tmp_path / "b" / "eval_report.json"
    for out in (out_a, out_b):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(_case_dir("case_1_pass")),
                "--out",
                str(out),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr

    bytes_a = out_a.read_bytes()
    bytes_b = out_b.read_bytes()
    assert bytes_a == bytes_b
    assert not bytes_a.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in bytes_a
    assert bytes_a.endswith(b"\n") and not bytes_a.endswith(b"\n\n")

    report = json.loads(bytes_a.decode("utf-8"))
    jsonschema.validate(instance=report, schema=_load_schema())


# ---------------------------------------------------------------------------
# Robustness / boundary tests
# ---------------------------------------------------------------------------


def test_manifest_corruption_reports_single_root_cause(tmp_path: Path) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    (case_dir / "raw" / "manifest.json").write_text("{broken json", encoding="utf-8")

    report = _evaluate(case_dir)

    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert report["process_finished"] is None
    assert report["mission_achieved"] is None
    assert set(report["metrics_status"].values()) == {"not_available"}
    assert len(report["missing_records"]) == 1
    record = report["missing_records"][0]
    assert record["file"] == "raw/manifest.json"
    assert record["code"] == "VC-01"
    assert record["missing"] == ["parse_error"]
    # Must not report duplicate count errors caused solely by the corrupt manifest.
    assert {r["code"] for r in report["missing_records"]} == {"VC-01"}
    # Evidence must reference only existing files (mission_state remains readable).
    assert report["evidence_refs"]
    assert all(item["file"] != "raw/manifest.json" for item in report["evidence_refs"])
    for item in report["evidence_refs"]:
        assert (case_dir / item["file"]).is_file()


def test_batch_level_abort_does_not_affect_ok_round(tmp_path: Path) -> None:
    case_dir = tmp_path / "round_01"
    src = _case_dir("case_1_pass") / "raw"
    dst = case_dir / "raw"
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("events.jsonl", "telemetry.csv", "manifest.json", "mission_state.jsonl"):
        _copy_file(src / name, dst / name)

    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    _write_batch_metadata(
        tmp_path,
        mission_id=manifest["mission_id"],
        rounds_row={
            "round": "1",
            "ok": "1",
            "mission_id": manifest["mission_id"],
            "condition": "local-10-rounds-plan-c-4x-retry",
            "reason": "mission-complete",
            "error": "",
            "sim_rate": "4.0",
            "recording_status": "ok",
        },
        summary_aborted_reason="another-round-was-aborted",
    )

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "PASS"
    assert report["process_finished"] is True
    assert report["mission_achieved"] is True
    assert report["missing_records"] == []


def test_batch_row_abort_marks_current_round_aborted(tmp_path: Path) -> None:
    case_dir = tmp_path / "round_01"
    src = _case_dir("case_1_pass") / "raw"
    dst = case_dir / "raw"
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("events.jsonl", "telemetry.csv", "manifest.json", "mission_state.jsonl"):
        _copy_file(src / name, dst / name)

    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    _write_batch_metadata(
        tmp_path,
        mission_id=manifest["mission_id"],
        rounds_row={
            "round": "1",
            "ok": "0",
            "mission_id": manifest["mission_id"],
            "condition": "local-10-rounds-plan-c-4x-retry",
            "reason": "cancelled",
            "error": "sim-aborted",
            "sim_rate": "4.0",
            "recording_status": "ok",
        },
        summary_aborted_reason="sim-aborted",
    )

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "ABORTED"
    assert report["process_finished"] is False
    assert report["mission_achieved"] is False
    assert report["missing_records"] == []


def test_abnormal_field_types_do_not_crash(tmp_path: Path) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    events_path = case_dir / "raw" / "events.jsonl"
    lines: List[str] = []
    mutated = 0
    for line in events_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        if obj.get("schema") == "aei.afsim.weapon_event.v1" and mutated < 2:
            payload = obj.get("payload") or {}
            if (
                payload.get("event_type") == "KILLED"
                and payload.get("target_platform_name") == "B_AR-UAV1"
            ):
                payload["target_platform_name"] = ["B_AR-UAV1"]
                payload["engagement_serial"] = {"bad": 1}
                mutated += 1
            elif payload.get("event_type") == "FIRED" and payload.get(
                "weapon_system_name"
            ) == "agm":
                payload["engagement_serial"] = ["bad-serial"]
                mutated += 1
        lines.append(json.dumps(obj, ensure_ascii=False))
    events_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert report["mission_achieved"] is None
    assert all(value is None for value in report["metrics"].values())
    assert any(record["code"] == "VC-05" for record in report["missing_records"])
    jsonschema.validate(instance=report, schema=_load_schema())


def test_all_missing_core_files_produces_empty_evidence(tmp_path: Path) -> None:
    case_dir = tmp_path / "empty_round"
    (case_dir / "raw").mkdir(parents=True)
    report = _evaluate(case_dir)

    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert report["process_finished"] is None
    assert report["mission_achieved"] is None
    assert report["evidence_refs"] == []
    assert all(value is None for value in report["metrics"].values())
    assert {r["file"] for r in report["missing_records"]} == {
        "raw/events.jsonl",
        "raw/manifest.json",
        "raw/mission_state.jsonl",
        "raw/telemetry.csv",
    }
    jsonschema.validate(instance=report, schema=_load_schema())


def test_abnormal_manifest_field_types_are_reported_not_crash(tmp_path: Path) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    manifest_path = case_dir / "raw" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"] = "not-an-object"
    manifest["event_records"] = ["not-an-int"]
    manifest["status"] = {"bad": True}
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert report["process_finished"] is None
    assert report["mission_achieved"] is None
    assert set(report["metrics_status"].values()) == {"not_available"}
    assert len(report["missing_records"]) == 1
    record = report["missing_records"][0]
    assert record["file"] == "raw/manifest.json"
    assert record["code"] == "VC-01"
    assert {
        "files:invalid_type",
        "event_records:invalid_type",
        "status:invalid_type",
    } <= set(record["missing"])
    assert {r["code"] for r in report["missing_records"]} == {"VC-01"}
    for item in report["evidence_refs"]:
        assert (case_dir / item["file"]).is_file()
    jsonschema.validate(instance=report, schema=_load_schema())


def test_abnormal_mission_state_types_are_reported_not_crash(tmp_path: Path) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    ms_path = case_dir / "raw" / "mission_state.jsonl"
    lines = [
        json.loads(line)
        for line in ms_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    lines[-1]["phase"] = "not-a-phase"
    lines[-1]["summary"] = []
    lines[-1]["destroyed_nodes"] = "not-a-list"
    lines[-1]["events_new"] = {}
    ms_path.write_text(
        "\n".join(
            json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            for obj in lines
        )
        + "\n",
        encoding="utf-8",
    )

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert report["process_finished"] is None
    assert report["mission_achieved"] is None
    assert any(record["code"] == "VC-06" for record in report["missing_records"])
    vc06 = next(r for r in report["missing_records"] if r["code"] == "VC-06")
    assert {
        "phase:invalid_value",
        "summary:invalid_type",
        "destroyed_nodes:invalid_type",
        "events_new:invalid_type",
    } <= set(vc06["missing"])
    for item in report["evidence_refs"]:
        assert (case_dir / item["file"]).is_file()
    jsonschema.validate(instance=report, schema=_load_schema())


def test_events_numeric_field_types_are_validated(tmp_path: Path) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    events = _read_events(case_dir)
    weapon_events = [
        event
        for event in events
        if event.get("schema") == "aei.afsim.weapon_event.v1"
    ]
    assert len(weapon_events) >= 2
    weapon_events[0]["sim_time_s"] = "not-a-number"
    weapon_events[0]["record_seq"] = "bad-record-seq"
    weapon_events[1]["event_seq"] = "bad-event-seq"
    _write_events_and_sync_manifest(case_dir, events)

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert report["mission_achieved"] is None
    vc05 = next(record for record in report["missing_records"] if record["code"] == "VC-05")
    assert {
        "sim_time_s:invalid_type",
        "record_seq:invalid_type",
        "event_seq:invalid_type",
    } <= set(vc05["missing"])
    assert set(report["metrics_status"].values()) == {"not_available"}
    jsonschema.validate(instance=report, schema=_load_schema())


def test_telemetry_numeric_field_types_are_validated(tmp_path: Path) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    header, rows = _read_telemetry(case_dir)
    assert len(rows) >= 4
    rows[0]["record_seq"] = "not-an-int"
    rows[1]["frame_seq"] = "1.5"
    rows[2]["platform_index"] = ""
    rows[3]["sim_time_s"] = "NaN"
    _write_telemetry(case_dir, header, rows)

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert report["mission_achieved"] is None
    vc04 = next(record for record in report["missing_records"] if record["code"] == "VC-04")
    assert {
        "record_seq:invalid_type",
        "frame_seq:invalid_type",
        "platform_index:invalid_type",
        "sim_time_s:invalid_type",
    } <= set(vc04["missing"])
    assert report["metrics"]["red_nodes_destroyed_ratio"] is None
    assert report["metrics_status"]["red_nodes_destroyed_ratio"] == "not_available"
    assert report["metrics"]["blue_survivors"] is None
    assert report["metrics_status"]["blue_survivors"] == "not_available"
    jsonschema.validate(instance=report, schema=_load_schema())


def test_mission_state_numeric_field_types_are_validated(tmp_path: Path) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    lines = _read_mission_state(case_dir)
    assert len(lines) >= 2
    lines[1]["sim_time_s"] = "not-a-number"
    mutated_event = False
    for obj in lines:
        events_new = obj.get("events_new")
        if not isinstance(events_new, list):
            continue
        for event in events_new:
            if isinstance(event, dict):
                event["sim_time_s"] = "not-a-number"
                event["seq"] = "bad-seq"
                mutated_event = True
                break
        if mutated_event:
            break
    assert mutated_event
    _write_mission_state(case_dir, lines)

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert report["mission_achieved"] is None
    vc06 = next(record for record in report["missing_records"] if record["code"] == "VC-06")
    assert {
        "sim_time_s:invalid_type",
        "events_new.sim_time_s:invalid_type",
        "events_new.seq:invalid_type",
    } <= set(vc06["missing"])
    assert report["metrics"]["roe_violations"] is None
    assert report["metrics_status"]["roe_violations"] == "not_available"
    jsonschema.validate(instance=report, schema=_load_schema())


def test_run_id_mismatch_is_reported_as_vc07(tmp_path: Path) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    events = _read_events(case_dir)
    events[0]["run_id"] = "another-run-id"
    _write_events_and_sync_manifest(case_dir, events)

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert report["mission_achieved"] is None
    vc07 = next(record for record in report["missing_records"] if record["code"] == "VC-07")
    assert vc07["file"] == "raw/events.jsonl"
    assert vc07["missing"] == ["run_id:mismatch"]
    jsonschema.validate(instance=report, schema=_load_schema())


def test_no_agm_fired_yields_not_applicable_hit_rate_and_zero_ammo(
    tmp_path: Path,
) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    events = _read_events(case_dir)
    filtered: List[Dict[str, Any]] = []
    removed = 0
    for event in events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if (
            event.get("schema") == "aei.afsim.weapon_event.v1"
            and payload.get("event_type") == "FIRED"
            and str(payload.get("weapon_system_name", "")).lower() == "agm"
        ):
            removed += 1
            continue
        filtered.append(event)
    assert removed > 0
    _write_events_and_sync_manifest(case_dir, filtered)

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "PASS"
    assert report["missing_records"] == []
    assert report["metrics"]["weapon_hit_rate"] is None
    assert report["metrics_status"]["weapon_hit_rate"] == "not_applicable"
    assert report["metrics"]["single_target_ammo"] == 0.0
    assert report["metrics_status"]["single_target_ammo"] == "ok"
    assert report["metrics"]["red_nodes_destroyed_ratio"] == 1.0
    jsonschema.validate(instance=report, schema=_load_schema())


def test_r01_zero_yields_not_applicable_single_target_ammo(
    tmp_path: Path,
) -> None:
    case_dir = _clone_fixture(tmp_path, "case_1_pass")
    red_nodes = {"R_S01", "R_S02", "R_F01", "R_C01", "R_G01"}
    events = _read_events(case_dir)
    filtered: List[Dict[str, Any]] = []
    removed = 0
    for event in events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if (
            event.get("schema") == "aei.afsim.weapon_event.v1"
            and payload.get("event_type") == "KILLED"
            and payload.get("target_platform_name") in red_nodes
        ):
            removed += 1
            continue
        filtered.append(event)
    assert removed > 0
    _write_events_and_sync_manifest(case_dir, filtered)

    lines = _read_mission_state(case_dir)
    final = lines[-1]
    final["destroyed_nodes"] = []
    final["alive_nodes"] = sorted(red_nodes)
    final["radar_clear"] = False
    summary = final.get("summary") if isinstance(final.get("summary"), dict) else {}
    summary["node_destroyed_by"] = {}
    final["summary"] = summary
    _write_mission_state(case_dir, lines)

    report = _evaluate(case_dir)
    assert report["verdict_status"] == "FAIL"
    assert report["missing_records"] == []
    assert report["metrics"]["red_nodes_destroyed_ratio"] == 0.0
    assert report["metrics"]["single_target_ammo"] is None
    assert report["metrics_status"]["single_target_ammo"] == "not_applicable"
    assert report["metrics"]["weapon_hit_rate"] == 1.0
    assert report["metrics_status"]["weapon_hit_rate"] == "ok"
    jsonschema.validate(instance=report, schema=_load_schema())


def test_1222_ten_rounds_regression_if_batch_available() -> None:
    batch_value = os.environ.get("R04_BATCH_DIR")
    if not batch_value:
        pytest.skip("R04_BATCH_DIR is not set; 1222 batch data is not available")
    batch_dir = Path(batch_value)
    if not batch_dir.is_dir():
        pytest.skip(f"R04_BATCH_DIR is not a directory: {batch_dir}")

    expected_single_target_ammo = {
        1: 0.8,
        2: 0.4,
        3: 0.8,
        4: 0.8,
        5: 0.6,
        6: 0.8,
        7: 0.6,
        8: 0.8,
        9: 0.6,
        10: 0.8,
    }
    expected_base_metrics = {
        "red_nodes_destroyed_ratio": 1.0,
        "blue_survivors": 3,
        "weapon_hit_rate": 1.0,
        "roe_violations": 0,
        "blue_loss_rate": 0.625,
    }
    run_ids = set()
    for round_no in range(1, 11):
        round_dir = batch_dir / f"round_{round_no:02d}"
        if not round_dir.is_dir():
            pytest.skip(f"missing 1222 round directory: {round_dir}")
        report = _evaluate(round_dir)
        assert report["verdict_status"] == "PASS"
        assert report["process_finished"] is True
        assert report["mission_achieved"] is True
        assert report["missing_records"] == []
        expected_metrics = dict(expected_base_metrics)
        expected_metrics["single_target_ammo"] = expected_single_target_ammo[round_no]
        assert report["metrics"] == expected_metrics
        assert set(report["metrics_status"].values()) == {"ok"}
        jsonschema.validate(instance=report, schema=_load_schema())
        run_ids.add(report["run_id"])
    assert len(run_ids) == 10


def test_batch_all_pass_summary_and_csv(tmp_path: Path) -> None:
    batch_dir = _create_batch(
        tmp_path, ["case_1_pass", "case_1_pass"], name="batch_all_pass"
    )
    out_json = tmp_path / "out" / "batch_eval_summary.json"
    out_csv = tmp_path / "out" / "batch_eval_summary.csv"
    result = _run_batch_cli(batch_dir, out_json, out_csv)
    assert result.returncode == 0, result.stderr

    summary = json.loads(out_json.read_text(encoding="utf-8"))
    assert summary["schema"] == "pastar.eval.batch_summary.v1"
    assert summary["batch_id"] == "batch_all_pass"
    assert summary["total_rounds"] == 2
    assert summary["verdict_counts"] == {
        "PASS": 2,
        "FAIL": 0,
        "INCONCLUSIVE_MISSING_DATA": 0,
        "ABORTED": 0,
    }
    assert summary["pass_rate"] == 1.0
    assert summary["failed_rounds"] == []
    assert summary["metrics_summary"]["red_nodes_destroyed_ratio"] == {
        "mean": 1.0,
        "min": 1.0,
        "max": 1.0,
        "valid_rounds": 2,
    }
    assert summary["metrics_summary"]["blue_survivors"] == {
        "mean": 3.0,
        "min": 3,
        "max": 3,
        "valid_rounds": 2,
    }
    assert summary["metrics_summary"]["single_target_ammo"]["mean"] == 0.8
    assert summary["metrics_summary"]["roe_violations_total"] == 0
    assert len(summary["rounds"]) == 2
    for row in summary["rounds"]:
        assert set(row) == set(te.BATCH_ROUND_FIELDS)
        assert row["verdict_status"] == "PASS"
        assert row["red_nodes_destroyed_ratio"] == 1.0

    csv_bytes = out_csv.read_bytes()
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in csv_bytes
    rows = list(
        csv.DictReader(out_csv.read_text(encoding="utf-8-sig").splitlines())
    )
    assert len(rows) == 2
    assert list(rows[0]) == list(te.BATCH_ROUND_FIELDS)
    assert rows[0]["round"] == "round_01"
    assert rows[0]["verdict_status"] == "PASS"
    assert rows[0]["weapon_hit_rate"] == "1.0"


def test_batch_mixed_verdicts_and_null_metric_handling(tmp_path: Path) -> None:
    batch_dir = _create_batch(
        tmp_path,
        ["case_1_pass", "case_2_fail", "case_4_aborted", "case_3_missing_data"],
        name="batch_mixed",
    )
    out_json = tmp_path / "out" / "batch_eval_summary.json"
    out_csv = tmp_path / "out" / "batch_eval_summary.csv"
    result = _run_batch_cli(batch_dir, out_json, out_csv)
    assert result.returncode == 0, result.stderr

    summary = json.loads(out_json.read_text(encoding="utf-8"))
    assert summary["total_rounds"] == 4
    assert summary["verdict_counts"] == {
        "PASS": 1,
        "FAIL": 1,
        "INCONCLUSIVE_MISSING_DATA": 1,
        "ABORTED": 1,
    }
    assert summary["pass_rate"] == 0.25
    assert summary["metrics_summary"]["red_nodes_destroyed_ratio"] == {
        "mean": 0.866667,
        "min": 0.8,
        "max": 1.0,
        "valid_rounds": 3,
    }
    assert summary["metrics_summary"]["blue_survivors"]["valid_rounds"] == 3
    assert summary["metrics_summary"]["weapon_hit_rate"]["valid_rounds"] == 3
    assert summary["metrics_summary"]["blue_loss_rate"]["valid_rounds"] == 3
    assert summary["metrics_summary"]["single_target_ammo"]["mean"] == 0.766667
    assert summary["metrics_summary"]["single_target_ammo"]["valid_rounds"] == 3
    assert summary["metrics_summary"]["roe_violations_total"] == 0

    failed = summary["failed_rounds"]
    assert [item["round"] for item in failed] == [
        "round_02",
        "round_03",
        "round_04",
    ]
    by_round = {item["round"]: item for item in failed}
    assert by_round["round_02"]["verdict_status"] == "FAIL"
    assert "red_nodes_destroyed_ratio=0.8" in by_round["round_02"]["summary"]
    assert by_round["round_03"]["verdict_status"] == "ABORTED"
    assert by_round["round_04"]["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert by_round["round_04"]["missing_records"]
    assert "missing_records:" in by_round["round_04"]["summary"]

    rows = summary["rounds"]
    assert [row["round"] for row in rows] == [
        "round_01",
        "round_02",
        "round_03",
        "round_04",
    ]
    assert rows[3]["red_nodes_destroyed_ratio"] is None
    assert rows[3]["blue_survivors"] is None
    assert rows[3]["missing_records_count"] == 1

    csv_rows = list(
        csv.DictReader(out_csv.read_text(encoding="utf-8-sig").splitlines())
    )
    assert len(csv_rows) == 4
    assert csv_rows[3]["verdict_status"] == "INCONCLUSIVE_MISSING_DATA"
    assert csv_rows[3]["red_nodes_destroyed_ratio"] == ""
    assert csv_rows[3]["blue_survivors"] == ""
    assert csv_rows[3]["missing_records_count"] == "1"


def test_batch_cli_outputs_are_byte_deterministic(tmp_path: Path) -> None:
    batch_dir = _create_batch(
        tmp_path, ["case_1_pass", "case_2_fail"], name="batch_deterministic"
    )
    out_a_json = tmp_path / "a" / "summary.json"
    out_a_csv = tmp_path / "a" / "summary.csv"
    out_b_json = tmp_path / "b" / "summary.json"
    out_b_csv = tmp_path / "b" / "summary.csv"
    result_a = _run_batch_cli(batch_dir, out_a_json, out_a_csv)
    result_b = _run_batch_cli(batch_dir, out_b_json, out_b_csv)
    assert result_a.returncode == 0, result_a.stderr
    assert result_b.returncode == 0, result_b.stderr

    json_bytes = out_a_json.read_bytes()
    csv_bytes = out_a_csv.read_bytes()
    assert json_bytes == out_b_json.read_bytes()
    assert csv_bytes == out_b_csv.read_bytes()
    assert not json_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in json_bytes
    assert json_bytes.endswith(b"\n") and not json_bytes.endswith(b"\n\n")
    assert b"\r\n" not in csv_bytes
    assert csv_bytes.endswith(b"\n") and not csv_bytes.endswith(b"\n\n")


def test_batch_cli_requires_csv_and_rejects_mixed_modes(tmp_path: Path) -> None:
    batch_dir = _create_batch(tmp_path, ["case_1_pass"], name="batch_cli_check")
    out_json = tmp_path / "summary.json"
    missing_csv = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--batch",
            str(batch_dir),
            "--out",
            str(out_json),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert missing_csv.returncode == 2
    assert "--csv" in missing_csv.stderr

    mixed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            str(batch_dir / "round_01"),
            "--batch",
            str(batch_dir),
            "--out",
            str(out_json),
            "--csv",
            str(tmp_path / "summary.csv"),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert mixed.returncode == 2
    assert "--batch" in mixed.stderr
