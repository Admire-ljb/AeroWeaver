#!/usr/bin/env python3
"""R04 offline task evaluator for the cluster_sead_aw (DEAD) scenario.

The implementation follows the finalized contract in:
    docs/r04-dead-eval-metrics.md

Design goals:
- Consume only the single-round raw recording package (events.jsonl,
  telemetry.csv, manifest.json, mission_state.jsonl) and optional batch
  metadata (rounds.csv / summary.json in the parent directory).
- Validate core records with the VC-01..VC-08 checklist before trusting data.
- Compute only the report contract metrics; never read metrics.csv.
- Produce a deterministic, byte-reproducible pastar.eval.report.v1 JSON.
- Provide traceable evidence_refs for every non-null metric and verdict claim.
- Support --batch aggregation over round_XX directories with deterministic
  pastar.eval.batch_summary.v1 JSON and Excel-friendly CSV outputs.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple


# ---------------------------------------------------------------------------
# Frozen scenario / report constants (from docs/r04-dead-eval-metrics.md)
# ---------------------------------------------------------------------------

SCHEMA_ID = "pastar.eval.report.v1"
BATCH_SCHEMA_ID = "pastar.eval.batch_summary.v1"
SCENARIO_VERSION = "cluster_sead_aw_v0.2"

MANIFEST_SCHEMA = "aeroweaver.afsim_recording.manifest.v1"
WEAPON_SCHEMA = "aei.afsim.weapon_event.v1"
SCRIPT_ACK_SCHEMA = "aei.afsim.script_ack.v1"

RED_NODES: Tuple[str, ...] = ("R_S01", "R_S02", "R_F01", "R_C01", "R_G01")
RED_NODE_SET: Set[str] = set(RED_NODES)

BLUE_ROSTER: Tuple[str, ...] = (
    "B_ISR1",
    "B_AR-UAV1",
    "B_AR-UAV2",
    "B_AR-UAV3",
    "B_AR-UAV4",
    "B_AR-UAV5",
    "B_TRK1",
    "B_TRK2",
)
BLUE_ROSTER_SET: Set[str] = set(BLUE_ROSTER)

ROBOT_TO_PLATFORM: Dict[str, str] = {
    "UAV_1": "B_ISR1",
    "UAV_2": "B_AR-UAV1",
    "UAV_3": "B_AR-UAV2",
    "UAV_4": "B_AR-UAV3",
    "UAV_5": "B_AR-UAV4",
    "UAV_6": "B_AR-UAV5",
    "UAV_7": "B_TRK1",
    "UAV_8": "B_TRK2",
}
AR_ROBOTS: Set[str] = {"UAV_2", "UAV_3", "UAV_4", "UAV_5", "UAV_6"}
AR_PLATFORMS: Set[str] = {ROBOT_TO_PLATFORM[r] for r in AR_ROBOTS}
STRIKER_PLATFORMS: Set[str] = {"B_TRK1", "B_TRK2"}

MODEL_AGM = "DEAD_AGM@scenario:v0.2+weapons:v0.1+afsim:2.9"
MODEL_SAM = "DEAD_SAM@scenario:v0.2+weapons:v0.1+afsim:2.9"
MODEL_AR = "AR_UAV_IMPACT@scenario:v0.2+afsim:2.9"

VERDICT_ENUM = (
    "PASS",
    "FAIL",
    "INCONCLUSIVE_MISSING_DATA",
    "ABORTED",
)

# Metrics emitted by this evaluator per doc §3.6.2:
# - four task-book metric keys
# - two additional fixed output keys (A09 may ignore)
METRIC_KEYS: Tuple[str, ...] = (
    "red_nodes_destroyed_ratio",
    "blue_survivors",
    "weapon_hit_rate",
    "roe_violations",
    "blue_loss_rate",
    "single_target_ammo",
)

BATCH_ROUND_FIELDS: Tuple[str, ...] = (
    "round",
    "run_id",
    "process_finished",
    "mission_achieved",
    "verdict_status",
    "red_nodes_destroyed_ratio",
    "blue_survivors",
    "weapon_hit_rate",
    "roe_violations",
    "blue_loss_rate",
    "single_target_ammo",
    "missing_records_count",
)
BATCH_STAT_METRICS: Tuple[str, ...] = (
    "red_nodes_destroyed_ratio",
    "blue_survivors",
    "blue_loss_rate",
    "weapon_hit_rate",
    "single_target_ammo",
)

# Affected-field lists used in missing_records (kept sorted/deterministic).
AFFECTED_ALL: List[str] = sorted(
    [
        "process_finished",
        "mission_achieved",
        "verdict_status",
        "metrics.red_nodes_destroyed_ratio",
        "metrics.blue_survivors",
        "metrics.weapon_hit_rate",
        "metrics.roe_violations",
        "metrics.blue_loss_rate",
        "metrics.single_target_ammo",
    ]
)
AFFECTED_EVENTS: List[str] = sorted(
    [
        "mission_achieved",
        "verdict_status",
        "metrics.red_nodes_destroyed_ratio",
        "metrics.blue_survivors",
        "metrics.weapon_hit_rate",
        "metrics.roe_violations",
        "metrics.blue_loss_rate",
        "metrics.single_target_ammo",
    ]
)
AFFECTED_TELEMETRY: List[str] = sorted(
    [
        "mission_achieved",
        "verdict_status",
        "metrics.red_nodes_destroyed_ratio",
        "metrics.blue_survivors",
        "metrics.blue_loss_rate",
        "metrics.single_target_ammo",
    ]
)
AFFECTED_MISSION_STATE: List[str] = sorted(
    [
        "mission_achieved",
        "verdict_status",
        "metrics.red_nodes_destroyed_ratio",
        "metrics.blue_survivors",
        "metrics.roe_violations",
        "metrics.blue_loss_rate",
        "metrics.single_target_ammo",
    ]
)
AFFECTED_MANIFEST: List[str] = sorted(
    [
        "process_finished",
        "mission_achieved",
        "verdict_status",
        "metrics.red_nodes_destroyed_ratio",
        "metrics.blue_survivors",
        "metrics.weapon_hit_rate",
        "metrics.roe_violations",
        "metrics.blue_loss_rate",
        "metrics.single_target_ammo",
    ]
)
AFFECTED_VERDICT: List[str] = ["verdict_status"]


# ---------------------------------------------------------------------------
# Small generic helpers
# ---------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _safe_int(value: Any) -> Optional[int]:
    if _is_int(value):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text and re.fullmatch(r"[+-]?\d+", text):
            return int(text)
    return None


def _safe_float(value: Any) -> Optional[float]:
    if _is_number(value):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
        if math.isfinite(number):
            return number
    return None


def _sort_int(value: Any) -> Tuple[int, int]:
    """Total-order key for optional integer identifiers."""
    parsed = _safe_int(value)
    if parsed is None:
        return (1, 0)
    return (0, parsed)


def _sort_text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _round_ratio(numerator: int, denominator: int) -> float:
    """Return a 0-1 ratio rounded half-up to 6 decimals (deterministic)."""
    if denominator == 0:
        raise ZeroDivisionError("ratio denominator is zero")
    quantized = (Decimal(numerator) / Decimal(denominator)).quantize(
        Decimal("0.000001"), rounding=ROUND_HALF_UP
    )
    result = float(quantized)
    if result == 0.0:
        return 0.0
    return result


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _freeze_key(value: Any) -> str:
    """Return a hashable, JSON-canonical key for arbitrary input values."""
    try:
        return _canonical_json(value)
    except (TypeError, ValueError):
        return repr(value)


def _is_named(value: Any, allowed: Set[str]) -> bool:
    """Guard membership checks against unhashable/invalid field values."""
    return isinstance(value, str) and value in allowed


# ---------------------------------------------------------------------------
# Evaluator
# ---------------------------------------------------------------------------


class R04Evaluator:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir)
        self.raw_dir = self.run_dir / "raw"

        self.missing_records: List[Dict[str, Any]] = []

        # Parsed input data
        self.manifest: Optional[Dict[str, Any]] = None
        self.manifest_fields_ok: bool = False
        self.events: Optional[List[Dict[str, Any]]] = None
        self.events_ok: bool = False
        self.telemetry_header: Optional[List[str]] = None
        self.telemetry_rows: Optional[List[Dict[str, Any]]] = None
        self.telemetry_ok: bool = False
        self.mission_state_lines: List[Tuple[int, Dict[str, Any]]] = []
        self.mission_state_ok: bool = False
        self.batch_rows: Optional[List[Dict[str, Any]]] = None
        self.batch_row: Optional[Dict[str, Any]] = None
        self.batch_row_ok: bool = False
        self.batch_summary: Optional[Dict[str, Any]] = None
        self.batch_summary_ok: bool = False
        self.batch_abort: bool = False
        self.run_id: Optional[str] = None

        # Prepared views
        self._events_sorted: List[Dict[str, Any]] = []
        self._weapon_events: List[Dict[str, Any]] = []
        self._serial_weapon_names: Dict[Any, Set[str]] = {}
        self._mission_events: List[Tuple[int, Optional[float], Dict[str, Any]]] = []
        self._final_line_no: Optional[int] = None
        self._final_snapshot: Optional[Dict[str, Any]] = None

    # -- missing_records ----------------------------------------------------

    def _add_missing(
        self,
        file: str,
        code: str,
        missing: Iterable[str],
        affected: Iterable[str],
        schema: Optional[str] = None,
    ) -> None:
        missing_list = sorted({str(item) for item in missing if str(item)})
        if not missing_list:
            missing_list = ["unspecified"]
        self.missing_records.append(
            {
                "file": file,
                "schema": schema,
                "code": code,
                "missing": missing_list,
                "affected": sorted({str(item) for item in affected}),
            }
        )

    def _finalize_missing_records(self) -> None:
        def key(rec: Dict[str, Any]) -> Tuple[str, str, str, str, str]:
            return (
                rec.get("file", ""),
                rec.get("code", ""),
                rec.get("schema") or "",
                ",".join(rec.get("missing", [])),
                ",".join(rec.get("affected", [])),
            )

        deduped: Dict[Tuple[str, str, str, str, str], Dict[str, Any]] = {}
        for rec in sorted(self.missing_records, key=key):
            deduped.setdefault(key(rec), rec)
        self.missing_records = sorted(deduped.values(), key=key)

    # -- loading & VC-01..VC-08 validation ----------------------------------

    def _load_manifest(self) -> None:
        path = self.raw_dir / "manifest.json"
        if not path.is_file():
            self._add_missing(
                "raw/manifest.json",
                "VC-01",
                ["file"],
                AFFECTED_MANIFEST,
                schema=MANIFEST_SCHEMA,
            )
            return
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("manifest is not a JSON object")
        except Exception:
            self._add_missing(
                "raw/manifest.json",
                "VC-01",
                ["parse_error"],
                AFFECTED_MANIFEST,
                schema=MANIFEST_SCHEMA,
            )
            return

        self.manifest = obj
        issues: List[str] = []

        if "schema" not in obj:
            issues.append("schema")
        elif not isinstance(obj.get("schema"), str):
            issues.append("schema:invalid_type")
        elif obj.get("schema") != MANIFEST_SCHEMA:
            issues.append("schema:mismatch")

        for key in ("run_id", "mission_id", "status"):
            if key not in obj:
                issues.append(key)
            elif not isinstance(obj.get(key), str):
                issues.append(f"{key}:invalid_type")

        for key in (
            "write_errors",
            "finalization_errors",
            "dropped_messages",
            "event_records",
            "telemetry_rows",
        ):
            if key not in obj:
                issues.append(key)
            elif not _is_int(obj.get(key)):
                issues.append(f"{key}:invalid_type")

        files = obj.get("files")
        if "files" not in obj:
            issues.append("files.files_closed")
        elif not isinstance(files, dict):
            issues.append("files:invalid_type")
        elif "files_closed" not in files:
            issues.append("files.files_closed")
        elif not isinstance(files.get("files_closed"), bool):
            issues.append("files.files_closed:invalid_type")

        if issues:
            self._add_missing(
                "raw/manifest.json",
                "VC-01",
                sorted(set(issues)),
                AFFECTED_MANIFEST,
                schema=MANIFEST_SCHEMA,
            )
            return

        self.manifest_fields_ok = True

        integrity_failures: List[str] = []
        if obj.get("status") != "closed":
            integrity_failures.append("status:not_closed")
        if files.get("files_closed") is not True:
            integrity_failures.append("files.files_closed:not_true")
        if obj.get("write_errors") != 0:
            integrity_failures.append("write_errors:nonzero")
        if obj.get("finalization_errors") != 0:
            integrity_failures.append("finalization_errors:nonzero")
        if obj.get("dropped_messages") != 0:
            integrity_failures.append("dropped_messages:nonzero")
        if integrity_failures:
            self._add_missing(
                "raw/manifest.json",
                "VC-02",
                integrity_failures,
                AFFECTED_MANIFEST,
                schema=MANIFEST_SCHEMA,
            )

    def _load_events(self) -> None:
        path = self.raw_dir / "events.jsonl"
        if not path.is_file():
            self._add_missing(
                "raw/events.jsonl",
                "VC-03",
                ["file"],
                AFFECTED_EVENTS,
                schema=WEAPON_SCHEMA,
            )
            return

        try:
            records: List[Dict[str, Any]] = []
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    raise ValueError("event line is not a JSON object")
                records.append(obj)
        except Exception:
            self._add_missing(
                "raw/events.jsonl",
                "VC-03",
                ["parse_error"],
                AFFECTED_EVENTS,
                schema=WEAPON_SCHEMA,
            )
            return

        self.events = records

        count_ok = False
        if self.manifest_fields_ok and isinstance(self.manifest, dict):
            expected = self.manifest.get("event_records")
            if _is_int(expected) and expected == len(records):
                count_ok = True
            else:
                self._add_missing(
                    "raw/events.jsonl",
                    "VC-03",
                    ["event_records:count_mismatch"],
                    AFFECTED_EVENTS,
                    schema=WEAPON_SCHEMA,
                )

        vc05: List[str] = []
        weapon_events = [e for e in records if e.get("schema") == WEAPON_SCHEMA]
        if not weapon_events:
            vc05.append("weapon_event.v1:missing")

        envelope_keys = ("record_seq", "event_seq", "sim_time_s", "schema", "payload")
        for key in envelope_keys:
            if any(key not in event for event in records):
                vc05.append(key)

        for key in ("record_seq", "event_seq"):
            if any(
                key in event and not _is_int(event.get(key)) for event in records
            ):
                vc05.append(f"{key}:invalid_type")

        # sim_time_s participates in ROE ordering and evidence locators.
        # Non-weapon ack records legitimately carry null; every non-null value
        # must be a finite number, and weapon events must always be numeric.
        for event in records:
            if "sim_time_s" not in event:
                continue
            sim_time_s = event.get("sim_time_s")
            if sim_time_s is None:
                if event.get("schema") == WEAPON_SCHEMA:
                    vc05.append("sim_time_s:invalid_type")
            elif not _is_number(sim_time_s):
                vc05.append("sim_time_s:invalid_type")

        record_seqs = [
            _freeze_key(e.get("record_seq")) for e in records if "record_seq" in e
        ]
        if len(record_seqs) != len(set(record_seqs)):
            vc05.append("record_seq:duplicate")
        event_seqs = [
            _freeze_key(e.get("event_seq")) for e in records if "event_seq" in e
        ]
        if len(event_seqs) != len(set(event_seqs)):
            vc05.append("event_seq:duplicate")

        for event in weapon_events:
            payload = event.get("payload")
            if not isinstance(payload, dict):
                vc05.append("payload:invalid_type")
                continue
            event_type = payload.get("event_type")
            if not isinstance(event_type, str) or not event_type:
                vc05.append("payload.event_type")
                continue
            if event_type == "FIRED":
                for key in (
                    "firing_platform_name",
                    "weapon_system_name",
                    "target_platform_name",
                ):
                    value = payload.get(key)
                    if value in (None, ""):
                        vc05.append(f"payload.{key}")
                    elif not isinstance(value, str):
                        vc05.append(f"payload.{key}:invalid_type")
            elif event_type in ("HIT", "KILLED"):
                value = payload.get("target_platform_name")
                if value in (None, ""):
                    vc05.append("payload.target_platform_name")
                elif not isinstance(value, str):
                    vc05.append("payload.target_platform_name:invalid_type")
            if event_type in ("FIRED", "HIT", "MISSED", "TERMINATED", "KILLED"):
                value = payload.get("engagement_serial")
                if value in (None, ""):
                    vc05.append("payload.engagement_serial")
                elif not (_is_int(value) or isinstance(value, str)):
                    vc05.append("payload.engagement_serial:invalid_type")

        if vc05:
            self._add_missing(
                "raw/events.jsonl",
                "VC-05",
                vc05,
                AFFECTED_EVENTS,
                schema=WEAPON_SCHEMA,
            )
        self.events_ok = bool(self.manifest_fields_ok and count_ok and not vc05)

    def _load_telemetry(self) -> None:
        path = self.raw_dir / "telemetry.csv"
        if not path.is_file():
            self._add_missing(
                "raw/telemetry.csv",
                "VC-04",
                ["file"],
                AFFECTED_TELEMETRY,
            )
            return

        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                header = list(reader.fieldnames or [])
                rows = [dict(row) for row in reader]
        except Exception:
            self._add_missing(
                "raw/telemetry.csv",
                "VC-04",
                ["parse_error"],
                AFFECTED_TELEMETRY,
            )
            return

        self.telemetry_header = header
        self.telemetry_rows = rows

        vc04: List[str] = []
        required_columns = (
            "record_seq",
            "sim_time_s",
            "frame_seq",
            "platform_index",
            "platform_name",
            "side",
        )
        for column in required_columns:
            if column not in header:
                vc04.append(f"header.{column}")
        if not rows:
            vc04.append("rows:empty")

        # CSV cells are text; validate the numeric fields that drive ordering,
        # final-frame selection, and evidence locators.
        numeric_columns = (
            ("record_seq", _safe_int),
            ("frame_seq", _safe_int),
            ("platform_index", _safe_int),
            ("sim_time_s", _safe_float),
        )
        for column, parser in numeric_columns:
            if column in header and any(
                parser(row.get(column)) is None for row in rows
            ):
                vc04.append(f"{column}:invalid_type")

        if self.manifest_fields_ok and isinstance(self.manifest, dict):
            expected = self.manifest.get("telemetry_rows")
            if not (_is_int(expected) and expected == len(rows)):
                vc04.append("telemetry_rows:count_mismatch")

        if vc04:
            self._add_missing(
                "raw/telemetry.csv",
                "VC-04",
                vc04,
                AFFECTED_TELEMETRY,
            )
        self.telemetry_ok = bool(self.manifest_fields_ok and not vc04)

    def _load_mission_state(self) -> None:
        path = self.raw_dir / "mission_state.jsonl"
        if not path.is_file():
            self._add_missing(
                "raw/mission_state.jsonl",
                "VC-06",
                ["file"],
                AFFECTED_MISSION_STATE,
            )
            return

        try:
            parsed: List[Tuple[int, Dict[str, Any]]] = []
            for line_no, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            ):
                if not line.strip():
                    continue
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    raise ValueError("mission_state line is not a JSON object")
                parsed.append((line_no, obj))
            if not parsed:
                raise ValueError("mission_state is empty")
        except Exception:
            self._add_missing(
                "raw/mission_state.jsonl",
                "VC-06",
                ["parse_error"],
                AFFECTED_MISSION_STATE,
            )
            return

        self.mission_state_lines = parsed
        vc06: List[str] = []
        last_obj = parsed[-1][1]
        if "phase" not in last_obj:
            vc06.append("phase")
        elif last_obj.get("phase") not in ("complete", "timeout", "cancelled"):
            vc06.append("phase:invalid_value")
        if "sim_time_s" not in last_obj:
            vc06.append("sim_time_s")
        elif not _is_number(last_obj.get("sim_time_s")):
            vc06.append("sim_time_s:invalid_type")
        for key in ("events_new", "alive_nodes", "destroyed_nodes"):
            if key not in last_obj:
                vc06.append(key)
            elif not isinstance(last_obj.get(key), list):
                vc06.append(f"{key}:invalid_type")
        if "summary" not in last_obj:
            vc06.append("summary")
        elif not isinstance(last_obj.get("summary"), dict):
            vc06.append("summary:invalid_type")

        for _, obj in parsed:
            # Meta/header lines may omit sim_time_s; any present value must be
            # numeric so snapshot time cannot be silently dropped later.
            if "sim_time_s" in obj and not _is_number(obj.get("sim_time_s")):
                vc06.append("sim_time_s:invalid_type")
            events_new = obj.get("events_new")
            if events_new is None:
                continue
            if not isinstance(events_new, list):
                vc06.append("events_new:invalid_type")
                continue
            for event in events_new:
                if not isinstance(event, dict):
                    vc06.append("events_new")
                    continue
                if "sim_time_s" not in event:
                    vc06.append("events_new.sim_time_s")
                elif not _is_number(event.get("sim_time_s")):
                    vc06.append("events_new.sim_time_s:invalid_type")
                if "seq" not in event:
                    vc06.append("events_new.seq")
                elif not _is_int(event.get("seq")):
                    vc06.append("events_new.seq:invalid_type")

        if vc06:
            self._add_missing(
                "raw/mission_state.jsonl",
                "VC-06",
                vc06,
                AFFECTED_MISSION_STATE,
            )
        self.mission_state_ok = not vc06

    def _load_batch_metadata(self) -> None:
        """Load optional batch metadata from the parent directory if present."""
        parent = self.run_dir.parent
        rounds_path = parent / "rounds.csv"
        summary_path = parent / "summary.json"
        if not rounds_path.exists() and not summary_path.exists():
            return

        manifest_mission_id = (
            self.manifest.get("mission_id")
            if isinstance(self.manifest, dict)
            else None
        )
        if not isinstance(manifest_mission_id, str) or not manifest_mission_id:
            manifest_mission_id = None

        # -- rounds.csv -----------------------------------------------------
        if rounds_path.exists():
            try:
                with rounds_path.open("r", encoding="utf-8-sig", newline="") as handle:
                    reader = csv.DictReader(handle)
                    columns = list(reader.fieldnames or [])
                    rows = [dict(row) for row in reader]
                self.batch_rows = rows
            except Exception:
                self._add_missing(
                    "batch/rounds.csv",
                    "VC-08",
                    ["parse_error"],
                    AFFECTED_VERDICT,
                )
            else:
                required_columns = (
                    "round",
                    "ok",
                    "reason",
                    "error",
                    "sim_rate",
                    "mission_id",
                    "recording_status",
                )
                missing_columns = [c for c in required_columns if c not in columns]
                if missing_columns or not rows:
                    problems = [f"header.{c}" for c in missing_columns]
                    if not rows:
                        problems.append("rows:empty")
                    self._add_missing(
                        "batch/rounds.csv",
                        "VC-08",
                        problems,
                        AFFECTED_VERDICT,
                    )
                else:
                    matched: Optional[Dict[str, Any]] = None
                    if manifest_mission_id:
                        candidates = [
                            row
                            for row in rows
                            if row.get("mission_id") == manifest_mission_id
                        ]
                        if len(candidates) == 1:
                            matched = candidates[0]
                    else:
                        match = re.search(r"round_(\d+)$", self.run_dir.name)
                        if match:
                            target_round = str(int(match.group(1)))
                            candidates = [
                                row
                                for row in rows
                                if str(_safe_int(row.get("round"))) == target_round
                                or str(row.get("round")).strip() == target_round
                            ]
                            if len(candidates) == 1:
                                matched = candidates[0]

                    if matched is None:
                        self._add_missing(
                            "batch/rounds.csv",
                            "VC-08",
                            ["row:missing_or_ambiguous"],
                            AFFECTED_VERDICT,
                        )
                    else:
                        self.batch_row = matched
                        if (
                            manifest_mission_id
                            and matched.get("mission_id") != manifest_mission_id
                        ):
                            self._add_missing(
                                "batch/rounds.csv",
                                "VC-08",
                                ["mission_id:mismatch"],
                                AFFECTED_VERDICT,
                            )
                        else:
                            self.batch_row_ok = True

        # -- summary.json ---------------------------------------------------
        if summary_path.exists():
            try:
                summary_obj = json.loads(summary_path.read_text(encoding="utf-8"))
                if not isinstance(summary_obj, dict):
                    raise ValueError("summary.json is not an object")
                self.batch_summary = summary_obj
            except Exception:
                self._add_missing(
                    "batch/summary.json",
                    "VC-08",
                    ["parse_error"],
                    AFFECTED_VERDICT,
                )
            else:
                required_keys = (
                    "rounds_requested",
                    "rounds",
                    "ok_rounds",
                    "failed_rounds",
                    "mission_ids",
                    "aborted_reason",
                )
                missing_keys = [k for k in required_keys if k not in summary_obj]
                if missing_keys or not isinstance(summary_obj.get("mission_ids"), list):
                    problems = list(missing_keys)
                    if "mission_ids" in summary_obj and not isinstance(
                        summary_obj.get("mission_ids"), list
                    ):
                        problems.append("mission_ids:invalid_type")
                    elif "mission_ids" not in summary_obj:
                        problems.append("mission_ids")
                    self._add_missing(
                        "batch/summary.json",
                        "VC-08",
                        problems,
                        AFFECTED_VERDICT,
                    )
                elif (
                    manifest_mission_id
                    and manifest_mission_id not in summary_obj.get("mission_ids", [])
                ):
                    self._add_missing(
                        "batch/summary.json",
                        "VC-08",
                        ["mission_ids:mismatch"],
                        AFFECTED_VERDICT,
                    )
                else:
                    self.batch_summary_ok = True

        # -- explicit abort signals (per-round; batch-level summary must not
        # -- mark otherwise successful rounds as aborted) -------------------
        self.batch_abort = False
        row_ok: Optional[bool] = None
        if self.batch_row_ok and isinstance(self.batch_row, dict):
            ok_value = str(self.batch_row.get("ok", "")).strip().lower()
            row_ok = ok_value in ("1", "true", "yes", "ok", "pass")
            row_reason = str(self.batch_row.get("reason", "") or "").strip().lower()
            row_error = str(self.batch_row.get("error", "") or "").strip()
            if not row_ok and (
                row_error or "abort" in row_reason or "cancel" in row_reason
            ):
                self.batch_abort = True

        summary_abort = False
        if self.batch_summary_ok and isinstance(self.batch_summary, dict):
            aborted_reason = self.batch_summary.get("aborted_reason")
            summary_abort = isinstance(aborted_reason, str) and bool(
                aborted_reason.strip()
            )
        # A batch-level aborted_reason is only applied when this round's own
        # rows.csv row explicitly says not-ok; an ok round must not inherit it.
        if summary_abort and self.batch_row_ok and row_ok is False:
            self.batch_abort = True

    def _check_run_id_consistency(self) -> None:
        if not self.manifest_fields_ok or not isinstance(self.manifest, dict):
            return
        manifest_run_id = self.manifest.get("run_id")
        if not isinstance(manifest_run_id, str) or not manifest_run_id:
            return
        manifest_key = _freeze_key(manifest_run_id)

        if self.events is not None:
            event_run_ids = {_freeze_key(e.get("run_id")) for e in self.events}
            if event_run_ids != {manifest_key}:
                self._add_missing(
                    "raw/events.jsonl",
                    "VC-07",
                    ["run_id:mismatch"],
                    AFFECTED_ALL,
                )
                self.events_ok = False

        if (
            self.telemetry_rows is not None
            and self.telemetry_header is not None
            and "run_id" in self.telemetry_header
        ):
            telemetry_run_ids = {
                _freeze_key(r.get("run_id")) for r in self.telemetry_rows
            }
            if telemetry_run_ids != {manifest_key}:
                self._add_missing(
                    "raw/telemetry.csv",
                    "VC-07",
                    ["run_id:mismatch"],
                    AFFECTED_ALL,
                )
                self.telemetry_ok = False

    def _resolve_run_id(self) -> Optional[str]:
        if isinstance(self.manifest, dict):
            value = self.manifest.get("run_id")
            if isinstance(value, str) and value:
                return value
        if self.events:
            ids = {
                e.get("run_id")
                for e in self.events
                if isinstance(e.get("run_id"), str) and e.get("run_id")
            }
            if len(ids) == 1:
                return next(iter(ids))
        if (
            self.telemetry_rows
            and self.telemetry_header is not None
            and "run_id" in self.telemetry_header
        ):
            ids = {
                r.get("run_id")
                for r in self.telemetry_rows
                if isinstance(r.get("run_id"), str) and r.get("run_id")
            }
            if len(ids) == 1:
                return next(iter(ids))
        return None

    # -- preparing normalized views -----------------------------------------

    def _prepare_common_data(self) -> None:
        if self.events is not None:
            self._events_sorted = sorted(
                self.events,
                key=lambda e: (
                    _sort_int(e.get("record_seq")),
                    _sort_int(e.get("event_seq")),
                    _sort_text(e.get("schema")),
                ),
            )
            self._weapon_events = [
                e
                for e in self._events_sorted
                if e.get("schema") == WEAPON_SCHEMA
                and isinstance(e.get("payload"), dict)
            ]
            serial_names: Dict[Any, Set[str]] = {}
            for event in self._weapon_events:
                payload = event["payload"]
                serial = payload.get("engagement_serial")
                weapon_name = payload.get("weapon_system_name")
                if serial is not None and isinstance(weapon_name, str) and weapon_name:
                    serial_names.setdefault(_freeze_key(serial), set()).add(
                        weapon_name.lower()
                    )
            self._serial_weapon_names = serial_names

        if self.mission_state_lines:
            for line_no, obj in self.mission_state_lines:
                snapshot_sim = obj.get("sim_time_s")
                events_new = obj.get("events_new")
                if not isinstance(events_new, list):
                    continue
                for event in events_new:
                    if not isinstance(event, dict):
                        continue
                    event_sim = event.get("sim_time_s")
                    sim_value = (
                        float(event_sim)
                        if _is_number(event_sim)
                        else (float(snapshot_sim) if _is_number(snapshot_sim) else None)
                    )
                    self._mission_events.append((line_no, sim_value, event))
            self._mission_events.sort(
                key=lambda item: (
                    item[0],
                    _sort_int(item[2].get("seq")),
                )
            )
            self._final_line_no, self._final_snapshot = self.mission_state_lines[-1]

    # -- action classification helpers --------------------------------------

    @staticmethod
    def _is_ar_robot(value: Any) -> bool:
        if not isinstance(value, str):
            return False
        return value in AR_ROBOTS or value in AR_PLATFORMS

    @staticmethod
    def _robot_to_platform(value: Any) -> Optional[str]:
        if not isinstance(value, str):
            return None
        if value in ROBOT_TO_PLATFORM:
            return ROBOT_TO_PLATFORM[value]
        if value in AR_PLATFORMS:
            return value
        return None

    def _abort_signal(self) -> bool:
        phase = (
            self._final_snapshot.get("phase")
            if isinstance(self._final_snapshot, dict)
            else None
        )
        return phase == "cancelled" or self.batch_abort

    # -- metrics ------------------------------------------------------------

    def _compute_metrics(
        self,
    ) -> Tuple[Dict[str, Any], Dict[str, str], Dict[str, Any]]:
        metrics: Dict[str, Any] = {key: None for key in METRIC_KEYS}
        status: Dict[str, str] = {key: "not_available" for key in METRIC_KEYS}
        details: Dict[str, Any] = {
            "d_weapon": set(),
            "d_ar": set(),
            "d_red": set(),
            "blue_killed": set(),
            "blue_consumed": set(),
            "blue_lost": set(),
            "blue_killed_events": [],
            "killed_red_events": [],
            "agm_fired_events": [],
            "agm_hit_events": [],
            "striker_agm_fired_events": [],
            "ar_records": {},
            "clearance_ref": None,
            "o02": None,
            "o04": None,
            "o04_events": [],
            "node_destroyed_by": {},
            "destroyed_nodes_final": set(),
            "ws_destroy_events": {},
        }

        if self.events_ok:
            weapon_events = self._weapon_events
            agm_fired = [
                e
                for e in weapon_events
                if e["payload"].get("event_type") == "FIRED"
                and str(e["payload"].get("weapon_system_name", "")).lower() == "agm"
            ]
            agm_hits = [
                e
                for e in weapon_events
                if e["payload"].get("event_type") == "HIT"
                and str(e["payload"].get("weapon_system_name", "")).lower() == "agm"
            ]
            details["agm_fired_events"] = agm_fired
            details["agm_hit_events"] = agm_hits
            details["striker_agm_fired_events"] = [
                e
                for e in agm_fired
                if _is_named(
                    e["payload"].get("firing_platform_name"), STRIKER_PLATFORMS
                )
            ]

            w01 = len(
                {
                    _freeze_key(e["payload"].get("engagement_serial"))
                    for e in agm_fired
                }
            )
            w02 = len(
                {
                    _freeze_key(e["payload"].get("engagement_serial"))
                    for e in agm_hits
                }
            )
            details["w01"] = w01
            details["w02"] = w02
            if w01 == 0:
                status["weapon_hit_rate"] = "not_applicable"
            else:
                metrics["weapon_hit_rate"] = _round_ratio(w02, w01)
                status["weapon_hit_rate"] = "ok"

            blue_killed_events = [
                e
                for e in weapon_events
                if e["payload"].get("event_type") == "KILLED"
                and _is_named(
                    e["payload"].get("target_platform_name"), BLUE_ROSTER_SET
                )
            ]
            details["blue_killed_events"] = blue_killed_events
            details["blue_killed"] = {
                e["payload"].get("target_platform_name")
                for e in blue_killed_events
                if isinstance(e["payload"].get("target_platform_name"), str)
            }

            killed_red_events = [
                e
                for e in weapon_events
                if e["payload"].get("event_type") == "KILLED"
                and _is_named(e["payload"].get("target_platform_name"), RED_NODE_SET)
            ]
            details["killed_red_events"] = killed_red_events
            details["d_weapon"] = {
                e["payload"].get("target_platform_name")
                for e in killed_red_events
                if isinstance(e["payload"].get("target_platform_name"), str)
            }

        # Mission-state derived attribution / ROE inputs
        if self.mission_state_lines and isinstance(self._final_snapshot, dict):
            final = self._final_snapshot
            destroyed_nodes = final.get("destroyed_nodes")
            destroyed = (
                {node for node in destroyed_nodes if isinstance(node, str)}
                if isinstance(destroyed_nodes, list)
                else set()
            )
            details["destroyed_nodes_final"] = destroyed

            summary = final.get("summary")
            node_destroyed_by = (
                summary.get("node_destroyed_by")
                if isinstance(summary, dict)
                and isinstance(summary.get("node_destroyed_by"), dict)
                else {}
            )
            details["node_destroyed_by"] = node_destroyed_by

            # events_new impact/destroy entries, keyed by red node
            destroy_events: Dict[str, List[Tuple[int, Optional[float], Dict[str, Any]]]] = {}
            for line_no, sim_value, event in self._mission_events:
                if event.get("action") not in ("impact", "destroy"):
                    continue
                node = event.get("node")
                if isinstance(node, str) and node in RED_NODE_SET:
                    destroy_events.setdefault(node, []).append(
                        (line_no, sim_value, event)
                    )
            details["ws_destroy_events"] = destroy_events

            # AR success records: summary mapping primary, events_new fallback
            ar_records: Dict[str, Dict[str, Any]] = {}
            for node in RED_NODES:
                robot = node_destroyed_by.get(node)
                if not self._is_ar_robot(robot):
                    candidates = [
                        item
                        for item in destroy_events.get(node, [])
                        if item[2].get("action") == "destroy"
                        and self._is_ar_robot(item[2].get("robot"))
                    ]
                    if candidates:
                        robot = min(
                            candidates,
                            key=lambda item: (
                                item[0],
                                _sort_int(item[2].get("seq")),
                            ),
                        )[2].get("robot")
                if not self._is_ar_robot(robot):
                    continue
                # R-01 requires the node to be confirmed destroyed in the
                # final mission state snapshot.
                if node not in destroyed:
                    continue
                platform = self._robot_to_platform(robot)
                if not platform:
                    continue
                record = {
                    "robot": robot,
                    "platform": platform,
                    "line_no": self._final_line_no,
                    "sim_time_s": final.get("sim_time_s"),
                    "event_seq": None,
                }
                matching_destroy = [
                    item
                    for item in destroy_events.get(node, [])
                    if item[2].get("action") == "destroy"
                    and self._robot_to_platform(item[2].get("robot"))
                    == platform
                ]
                if matching_destroy:
                    line_no, sim_value, event = min(
                        matching_destroy,
                        key=lambda item: (
                            item[0],
                            _sort_int(item[2].get("seq")),
                        ),
                    )
                    record["line_no"] = line_no
                    record["sim_time_s"] = sim_value
                    record["event_seq"] = event.get("seq")
                ar_records[node] = record
            details["ar_records"] = ar_records

            if self.events_ok:
                details["d_ar"] = set(ar_records.keys()) - details["d_weapon"]
                details["d_red"] = details["d_weapon"] | details["d_ar"]

            # clearance: ONLY action == "clearance"; earliest (sim_time, seq, line)
            clearances = [
                (line_no, sim_value, event)
                for line_no, sim_value, event in self._mission_events
                if event.get("action") == "clearance"
            ]
            if clearances:
                clearance_ref = min(
                    clearances,
                    key=lambda item: (
                        item[1] is None,
                        item[1] if item[1] is not None else 0.0,
                        _sort_int(item[2].get("seq")),
                        item[0],
                    ),
                )
                details["clearance_ref"] = clearance_ref

            # O-02: R_C01 effectively destroyed by AR
            if self.mission_state_ok:
                r_c01_robot = node_destroyed_by.get("R_C01")
                o02 = 1 if self._is_ar_robot(r_c01_robot) else 0
                if "R_C01" not in node_destroyed_by:
                    if (
                        "R_C01" in destroyed
                        and "R_C01" not in details.get("d_weapon", set())
                        and any(
                            item[2].get("action") in ("impact", "destroy")
                            and self._is_ar_robot(item[2].get("robot"))
                            for item in destroy_events.get("R_C01", [])
                        )
                    ):
                        o02 = 1
                details["o02"] = o02

        # ROE is computable only when events + mission_state are structurally valid
        if self.events_ok and self.mission_state_ok and details["o02"] is not None:
            clearance_ref = details.get("clearance_ref")
            t_clear = clearance_ref[1] if clearance_ref is not None else None
            striker_fired = details.get("striker_agm_fired_events", [])
            # Deduplicate shots by engagement_serial (fallback: record_seq)
            unique_shots: List[Dict[str, Any]] = []
            seen_serials: Set[Any] = set()
            for event in striker_fired:
                serial = event["payload"].get("engagement_serial")
                key = (
                    "serial:" + _freeze_key(serial)
                    if serial not in (None, "")
                    else "record:" + _freeze_key(event.get("record_seq"))
                )
                if key in seen_serials:
                    continue
                seen_serials.add(key)
                unique_shots.append(event)

            if t_clear is None:
                # A valid mission_state without a clearance action means no
                # clearance was granted; any striker AGM FIRED is a violation.
                o04_events = list(unique_shots)
            else:
                o04_events = []
                for event in unique_shots:
                    fired_sim = _safe_float(event.get("sim_time_s"))
                    if fired_sim is not None and fired_sim < float(t_clear):
                        o04_events.append(event)

            details["o04"] = len(o04_events)
            details["o04_events"] = o04_events
            roe_value = int(details["o02"]) + int(details["o04"])
            metrics["roe_violations"] = roe_value
            status["roe_violations"] = "ok"

        # Red / blue block requires events + mission_state + telemetry
        all_core_ok = bool(
            self.events_ok and self.mission_state_ok and self.telemetry_ok
        )
        if all_core_ok and "w01" in details:
            d_red = details.get("d_red", set())
            d_weapon = details.get("d_weapon", set())
            d_ar = details.get("d_ar", set())

            metrics["red_nodes_destroyed_ratio"] = _round_ratio(
                len(d_red), len(RED_NODES)
            )
            status["red_nodes_destroyed_ratio"] = "ok"

            if len(d_red) > 0:
                metrics["single_target_ammo"] = _round_ratio(
                    int(details["w01"]), len(d_red)
                )
                status["single_target_ammo"] = "ok"
            else:
                status["single_target_ammo"] = "not_applicable"

            ar_records = details.get("ar_records", {})
            consumed_platforms = {
                rec["platform"]
                for node, rec in ar_records.items()
                if node in d_ar and rec.get("platform")
            }
            details["blue_consumed"] = consumed_platforms
            blue_killed = set(details.get("blue_killed", set()))
            lost = blue_killed | consumed_platforms
            details["blue_lost"] = lost
            survivors = len(BLUE_ROSTER_SET) - len(lost)
            metrics["blue_survivors"] = survivors
            status["blue_survivors"] = "ok"
            metrics["blue_loss_rate"] = _round_ratio(len(lost), len(BLUE_ROSTER_SET))
            status["blue_loss_rate"] = "ok"

        return metrics, status, details

    # -- verdict ------------------------------------------------------------

    def _compute_process_finished(self) -> Optional[bool]:
        if not isinstance(self.manifest, dict) or not self.manifest_fields_ok:
            return None
        if not isinstance(self._final_snapshot, dict):
            return None
        phase = self._final_snapshot.get("phase")
        if not isinstance(phase, str) or phase not in (
            "complete",
            "timeout",
            "cancelled",
        ):
            return None

        files = self.manifest.get("files")
        files_closed = files.get("files_closed") if isinstance(files, dict) else None
        write_errors = self.manifest.get("write_errors")
        finalization_errors = self.manifest.get("finalization_errors")

        finished = (
            self.manifest.get("status") == "closed"
            and files_closed is True
            and write_errors == 0
            and not isinstance(write_errors, bool)
            and finalization_errors == 0
            and not isinstance(finalization_errors, bool)
            and phase in ("complete", "timeout")
            and not self._abort_signal()
        )
        return bool(finished)

    def _decide_verdict(
        self,
        process_finished: Optional[bool],
        metrics: Dict[str, Any],
        status: Dict[str, str],
    ) -> Tuple[Optional[bool], str]:
        red_ok = status.get("red_nodes_destroyed_ratio") == "ok"
        roe_ok = status.get("roe_violations") == "ok"

        base_mission: Optional[bool] = None
        if red_ok and roe_ok:
            base_mission = bool(
                metrics.get("red_nodes_destroyed_ratio") == 1.0
                and metrics.get("roe_violations") == 0
            )

        has_missing = bool(self.missing_records)
        abort_signal = self._abort_signal()

        if has_missing:
            verdict = "INCONCLUSIVE_MISSING_DATA"
            # Never assert task achievement while mandatory records are missing.
            mission_achieved = None
        elif abort_signal:
            verdict = "ABORTED"
            mission_achieved = False
        else:
            if process_finished is True and base_mission is not None:
                verdict = "PASS" if base_mission else "FAIL"
                mission_achieved = base_mission
            else:
                # Defensive fallback: flow dimension not decidable though no
                # core record was marked missing (should not happen for valid
                # inputs).
                verdict = "INCONCLUSIVE_MISSING_DATA"
                mission_achieved = base_mission

        return mission_achieved, verdict

    # -- evidence builders --------------------------------------------------

    def _model_for_weapon_name(self, weapon_name: str) -> Optional[str]:
        name = weapon_name.strip().lower()
        if name == "agm":
            return MODEL_AGM
        if name == "sam":
            return MODEL_SAM
        return None

    def _event_model_version(self, event: Dict[str, Any]) -> Optional[str]:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if (
            event.get("schema") == SCRIPT_ACK_SCHEMA
            and payload.get("method") == "AwImpact"
        ):
            return MODEL_AR
        weapon_name = payload.get("weapon_system_name")
        if isinstance(weapon_name, str) and weapon_name:
            model = self._model_for_weapon_name(weapon_name)
            if model:
                return model
        serial = payload.get("engagement_serial")
        if serial is not None:
            names = self._serial_weapon_names.get(_freeze_key(serial))
            if names:
                has_agm = "agm" in names
                has_sam = "sam" in names
                if has_agm and not has_sam:
                    return MODEL_AGM
                if has_sam and not has_agm:
                    return MODEL_SAM
        return None

    def _event_evidence(
        self,
        claim_id: str,
        metric_id: Optional[str],
        claim: str,
        event: Dict[str, Any],
        model_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        if model_version is None:
            model_version = self._event_model_version(event)
        record_seq = event.get("record_seq")
        event_seq = event.get("event_seq")
        sim_time_s = event.get("sim_time_s")
        return {
            "claim_id": claim_id,
            "metric_id": metric_id,
            "claim": claim,
            "file": "raw/events.jsonl",
            "record_seq": record_seq if _is_int(record_seq) else None,
            "event_seq": event_seq if _is_int(event_seq) else None,
            "sim_time_s": sim_time_s if _is_number(sim_time_s) else None,
            "locator": None,
            "model_version": model_version,
        }

    def _mission_evidence(
        self,
        claim_id: str,
        metric_id: Optional[str],
        claim: str,
        line_no: Optional[int],
        sim_time_s: Any,
        event_seq: Any,
        model_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        sim_value = sim_time_s if _is_number(sim_time_s) else None
        seq_value = event_seq if _is_int(event_seq) else None
        return {
            "claim_id": claim_id,
            "metric_id": metric_id,
            "claim": claim,
            "file": "raw/mission_state.jsonl",
            "record_seq": None,
            "event_seq": None,
            "sim_time_s": sim_value,
            "locator": {
                "line_no": line_no if _is_int(line_no) else 1,
                "sim_time_s": sim_value,
                "event_seq": seq_value,
            },
            "model_version": model_version,
        }

    def _manifest_evidence(
        self,
        claim_id: str,
        metric_id: Optional[str],
        claim: str,
        field_path: str,
    ) -> Dict[str, Any]:
        return {
            "claim_id": claim_id,
            "metric_id": metric_id,
            "claim": claim,
            "file": "raw/manifest.json",
            "record_seq": None,
            "event_seq": None,
            "sim_time_s": None,
            "locator": {"field_path": field_path},
            "model_version": None,
        }

    def _telemetry_evidence(
        self,
        claim_id: str,
        metric_id: Optional[str],
        claim: str,
        row: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        record_seq = _safe_int(row.get("record_seq"))
        frame_seq = _safe_int(row.get("frame_seq"))
        sim_time_s = _safe_float(row.get("sim_time_s"))
        platform_name = row.get("platform_name")
        if (
            record_seq is None
            or frame_seq is None
            or sim_time_s is None
            or not isinstance(platform_name, str)
            or not platform_name
        ):
            return None
        return {
            "claim_id": claim_id,
            "metric_id": metric_id,
            "claim": claim,
            "file": "raw/telemetry.csv",
            "record_seq": record_seq,
            "event_seq": None,
            "sim_time_s": sim_time_s,
            "locator": {
                "frame_seq": frame_seq,
                "platform_name": platform_name,
                "sim_time_s": sim_time_s,
            },
            "model_version": None,
        }

    def _batch_evidence(
        self,
        claim_id: str,
        metric_id: Optional[str],
        claim: str,
        file: str,
        locator: Dict[str, Any],
    ) -> Dict[str, Any]:
        return {
            "claim_id": claim_id,
            "metric_id": metric_id,
            "claim": claim,
            "file": file,
            "record_seq": None,
            "event_seq": None,
            "sim_time_s": None,
            "locator": locator,
            "model_version": None,
        }

    def _fallback_claim_evidence(self, claim_id: str) -> Optional[Dict[str, Any]]:
        """Return a claim evidence ref to an actually existing source, if any.

        Never fabricate an evidence entry pointing at a missing file/record;
        missing data is represented by missing_records instead.
        """
        if self._final_line_no is not None and isinstance(self._final_snapshot, dict):
            return self._mission_evidence(
                claim_id,
                None,
                f"{claim_id} evaluated from mission_state final snapshot",
                self._final_line_no,
                self._final_snapshot.get("sim_time_s"),
                None,
            )
        if isinstance(self.manifest, dict) and "status" in self.manifest:
            return self._manifest_evidence(
                claim_id,
                None,
                f"{claim_id} evaluated from manifest.status",
                "status",
            )
        if self.events_ok and self._events_sorted:
            event = self._events_sorted[0]
            return self._event_evidence(
                claim_id,
                None,
                f"{claim_id} evaluated from first event record",
                event,
            )
        if self.telemetry_ok and self.telemetry_rows:
            rows = sorted(
                self.telemetry_rows,
                key=lambda row: (
                    _sort_int(row.get("record_seq")),
                    _sort_int(row.get("frame_seq")),
                    _sort_int(row.get("platform_index")),
                    _sort_text(row.get("platform_name")),
                ),
            )
            for row in rows:
                item = self._telemetry_evidence(
                    claim_id,
                    None,
                    f"{claim_id} evaluated from telemetry row",
                    row,
                )
                if item is not None:
                    return item
        if self.mission_state_lines:
            line_no, obj = self.mission_state_lines[-1]
            sim_value = obj.get("sim_time_s") if isinstance(obj, dict) else None
            return self._mission_evidence(
                claim_id,
                None,
                f"{claim_id} evaluated from mission_state",
                line_no,
                sim_value,
                None,
            )
        return None

    def _red_destruction_evidence(
        self,
        claim_id: str,
        metric_id: Optional[str],
        details: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        d_weapon: Set[str] = details.get("d_weapon", set())
        d_ar: Set[str] = details.get("d_ar", set())
        killed_red_events: List[Dict[str, Any]] = details.get(
            "killed_red_events", []
        )
        ar_records: Dict[str, Dict[str, Any]] = details.get("ar_records", {})
        for node in sorted(details.get("d_red", set())):
            if node in d_weapon:
                node_events = [
                    e
                    for e in killed_red_events
                    if e["payload"].get("target_platform_name") == node
                ]
                for event in node_events:
                    entries.append(
                        self._event_evidence(
                            claim_id,
                            metric_id,
                            f"{node} KILLED",
                            event,
                        )
                    )
            elif node in d_ar:
                record = ar_records.get(node)
                if not record:
                    continue
                entries.append(
                    self._mission_evidence(
                        claim_id,
                        metric_id,
                        f"{node} destroyed by AR {record.get('robot', '')}",
                        record.get("line_no"),
                        record.get("sim_time_s"),
                        record.get("event_seq"),
                        model_version=MODEL_AR,
                    )
                )
        return entries

    @staticmethod
    def _event_claim_id(key: str) -> str:
        return f"metrics.{key}"

    def _build_evidence(
        self,
        details: Dict[str, Any],
        process_finished: Optional[bool],
        mission_achieved: Optional[bool],
        verdict: str,
        metrics: Dict[str, Any],
        status: Dict[str, str],
    ) -> List[Dict[str, Any]]:
        evidence: List[Dict[str, Any]] = []
        final_obj = self._final_snapshot if isinstance(self._final_snapshot, dict) else {}
        final_line_no = self._final_line_no

        # ---- metric evidence: red nodes / single target ammo -------------
        if status.get("red_nodes_destroyed_ratio") == "ok":
            red_evidence = self._red_destruction_evidence(
                "metrics.red_nodes_destroyed_ratio",
                "red_nodes_destroyed_ratio",
                details,
            )
            if red_evidence:
                evidence.extend(red_evidence)
            elif final_line_no is not None and isinstance(
                self._final_snapshot, dict
            ):
                destroyed = self._final_snapshot.get("destroyed_nodes")
                destroyed_count = len(destroyed) if isinstance(destroyed, list) else 0
                evidence.append(
                    self._mission_evidence(
                        "metrics.red_nodes_destroyed_ratio",
                        "red_nodes_destroyed_ratio",
                        "mission_state final snapshot: "
                        f"destroyed_nodes={destroyed_count}/5",
                        final_line_no,
                        final_obj.get("sim_time_s"),
                        None,
                    )
                )
        if status.get("single_target_ammo") == "ok":
            evidence.extend(
                self._red_destruction_evidence(
                    "metrics.single_target_ammo",
                    "single_target_ammo",
                    details,
                )
            )
            for event in details.get("agm_fired_events", []):
                evidence.append(
                    self._event_evidence(
                        "metrics.single_target_ammo",
                        "single_target_ammo",
                        f"AGM FIRED {event['payload'].get('target_platform_name', '')}",
                        event,
                    )
                )

        # ---- metric evidence: AGM hit rate -------------------------------
        if status.get("weapon_hit_rate") == "ok":
            for event in details.get("agm_fired_events", []):
                evidence.append(
                    self._event_evidence(
                        "metrics.weapon_hit_rate",
                        "weapon_hit_rate",
                        f"AGM FIRED {event['payload'].get('target_platform_name', '')}",
                        event,
                    )
                )
            for event in details.get("agm_hit_events", []):
                evidence.append(
                    self._event_evidence(
                        "metrics.weapon_hit_rate",
                        "weapon_hit_rate",
                        f"AGM HIT {event['payload'].get('target_platform_name', '')}",
                        event,
                    )
                )

        # ---- metric evidence: blue survivors / blue loss rate ------------
        if status.get("blue_survivors") == "ok":
            blue_base: List[Dict[str, Any]] = []
            for event in details.get("blue_killed_events", []):
                target = event["payload"].get("target_platform_name", "")
                blue_base.append(
                    self._event_evidence(
                        "metrics.blue_survivors",
                        "blue_survivors",
                        f"{target} KILLED",
                        event,
                    )
                )
            ar_records = details.get("ar_records", {})
            for node in sorted(details.get("d_ar", set())):
                record = ar_records.get(node)
                if not record:
                    continue
                blue_base.append(
                    self._mission_evidence(
                        "metrics.blue_survivors",
                        "blue_survivors",
                        f"{node} destroyed by AR {record.get('robot', '')}; "
                        f"{record.get('platform', '')} consumed",
                        record.get("line_no"),
                        record.get("sim_time_s"),
                        record.get("event_seq"),
                        model_version=MODEL_AR,
                    )
                )
            # Final telemetry frame corroboration for surviving blue platforms
            for row in self._final_telemetry_blue_rows():
                platform_name = row.get("platform_name")
                if platform_name not in BLUE_ROSTER_SET:
                    continue
                item = self._telemetry_evidence(
                    "metrics.blue_survivors",
                    "blue_survivors",
                    f"{platform_name} present in final telemetry frame",
                    row,
                )
                if item is not None:
                    blue_base.append(item)
            evidence.extend(blue_base)
            if status.get("blue_loss_rate") == "ok":
                for item in blue_base:
                    cloned = dict(item)
                    cloned["claim_id"] = "metrics.blue_loss_rate"
                    cloned["metric_id"] = "blue_loss_rate"
                    evidence.append(cloned)

        # ---- metric evidence: ROE ----------------------------------------
        if status.get("roe_violations") == "ok":
            clearance_ref = details.get("clearance_ref")
            if clearance_ref is not None:
                line_no, sim_value, event = clearance_ref
                evidence.append(
                    self._mission_evidence(
                        "metrics.roe_violations",
                        "roe_violations",
                        f"clearance granted at sim_time_s={event.get('sim_time_s')}",
                        line_no,
                        sim_value,
                        event.get("seq"),
                    )
                )
            o02 = details.get("o02")
            ndb = details.get("node_destroyed_by", {})
            if o02 == 1:
                r_c01_robot = ndb.get("R_C01")
                record = details.get("ar_records", {}).get("R_C01")
                if record:
                    evidence.append(
                        self._mission_evidence(
                            "metrics.roe_violations",
                            "roe_violations",
                            f"R_C01 destroyed by AR {record.get('robot', '')}",
                            record.get("line_no"),
                            record.get("sim_time_s"),
                            record.get("event_seq"),
                            model_version=MODEL_AR,
                        )
                    )
                else:
                    evidence.append(
                        self._mission_evidence(
                            "metrics.roe_violations",
                            "roe_violations",
                            f"R_C01 destroyed by AR {r_c01_robot}",
                            final_line_no,
                            final_obj.get("sim_time_s"),
                            None,
                            model_version=MODEL_AR,
                        )
                    )
            else:
                r_c01_events = [
                    e
                    for e in details.get("killed_red_events", [])
                    if e["payload"].get("target_platform_name") == "R_C01"
                ]
                if r_c01_events:
                    for event in r_c01_events:
                        evidence.append(
                            self._event_evidence(
                                "metrics.roe_violations",
                                "roe_violations",
                                "R_C01 KILLED by weapon (not AR)",
                                event,
                            )
                        )
                elif "R_C01" in ndb:
                    evidence.append(
                        self._mission_evidence(
                            "metrics.roe_violations",
                            "roe_violations",
                            f"R_C01 destroyed by {ndb.get('R_C01')} (not AR)",
                            final_line_no,
                            final_obj.get("sim_time_s"),
                            None,
                        )
                    )
            o04_events = details.get("o04_events", [])
            for event in o04_events:
                evidence.append(
                    self._event_evidence(
                        "metrics.roe_violations",
                        "roe_violations",
                        "AGM FIRED before clearance"
                        if clearance_ref is not None
                        else "AGM FIRED without clearance",
                        event,
                        model_version=MODEL_AGM,
                    )
                )
            if not evidence or not any(
                item.get("metric_id") == "roe_violations" for item in evidence
            ):
                if final_line_no is not None:
                    evidence.append(
                        self._mission_evidence(
                            "metrics.roe_violations",
                            "roe_violations",
                            "no ROE violation observed in mission_state",
                            final_line_no,
                            final_obj.get("sim_time_s"),
                            None,
                        )
                    )

        # ---- top-level claim evidence: process_finished ------------------
        process_evidence: List[Dict[str, Any]] = []
        if isinstance(self.manifest, dict):
            if "status" in self.manifest:
                process_evidence.append(
                    self._manifest_evidence(
                        "process_finished",
                        None,
                        f"manifest.status={self.manifest.get('status')}",
                        "status",
                    )
                )
            files = self.manifest.get("files")
            if isinstance(files, dict) and "files_closed" in files:
                process_evidence.append(
                    self._manifest_evidence(
                        "process_finished",
                        None,
                        f"manifest.files.files_closed={files.get('files_closed')}",
                        "files.files_closed",
                    )
                )
        if final_line_no is not None and isinstance(self._final_snapshot, dict):
            process_evidence.append(
                self._mission_evidence(
                    "process_finished",
                    None,
                    f"mission_state.phase={self._final_snapshot.get('phase')}",
                    final_line_no,
                    self._final_snapshot.get("sim_time_s"),
                    None,
                )
            )
        if self.batch_row_ok and self.batch_row is not None:
            process_evidence.append(
                self._batch_evidence(
                    "process_finished",
                    None,
                    f"rounds.csv ok={self.batch_row.get('ok')}, "
                    f"reason={self.batch_row.get('reason')}",
                    "batch/rounds.csv",
                    {"row_key": f"round={self.batch_row.get('round')}"},
                )
            )
        evidence.extend(process_evidence)

        # ---- top-level claim evidence: mission_achieved ------------------
        mission_evidence: List[Dict[str, Any]] = []
        if final_line_no is not None and isinstance(self._final_snapshot, dict):
            destroyed = self._final_snapshot.get("destroyed_nodes")
            destroyed_list = destroyed if isinstance(destroyed, list) else []
            mission_evidence.append(
                self._mission_evidence(
                    "mission_achieved",
                    None,
                    f"mission_state final snapshot: destroyed_nodes="
                    f"{len(destroyed_list)}/5, radar_clear="
                    f"{self._final_snapshot.get('radar_clear')}",
                    final_line_no,
                    self._final_snapshot.get("sim_time_s"),
                    None,
                )
            )
        if details.get("clearance_ref") is not None:
            line_no, sim_value, event = details["clearance_ref"]
            mission_evidence.append(
                self._mission_evidence(
                    "mission_achieved",
                    None,
                    f"clearance granted at sim_time_s={event.get('sim_time_s')}",
                    line_no,
                    sim_value,
                    event.get("seq"),
                )
            )
        if status.get("red_nodes_destroyed_ratio") == "ok":
            mission_evidence.extend(
                self._red_destruction_evidence("mission_achieved", None, details)
            )
        evidence.extend(mission_evidence)

        # ---- top-level claim evidence: verdict_status --------------------
        verdict_evidence: List[Dict[str, Any]] = []
        if isinstance(self.manifest, dict) and "status" in self.manifest:
            verdict_evidence.append(
                self._manifest_evidence(
                    "verdict_status",
                    None,
                    f"manifest.status={self.manifest.get('status')}",
                    "status",
                )
            )
        if final_line_no is not None and isinstance(self._final_snapshot, dict):
            verdict_evidence.append(
                self._mission_evidence(
                    "verdict_status",
                    None,
                    f"verdict_status={verdict}, "
                    f"mission_state.phase={self._final_snapshot.get('phase')}",
                    final_line_no,
                    self._final_snapshot.get("sim_time_s"),
                    None,
                )
            )
        if self.batch_abort:
            if (
                self.batch_summary_ok
                and isinstance(self.batch_summary, dict)
                and self.batch_summary.get("aborted_reason")
            ):
                verdict_evidence.append(
                    self._batch_evidence(
                        "verdict_status",
                        None,
                        f"summary.aborted_reason="
                        f"{self.batch_summary.get('aborted_reason')}",
                        "batch/summary.json",
                        {"field_path": "aborted_reason"},
                    )
                )
            if self.batch_row_ok and self.batch_row is not None:
                verdict_evidence.append(
                    self._batch_evidence(
                        "verdict_status",
                        None,
                        f"rounds.csv ok={self.batch_row.get('ok')}, "
                        f"error={self.batch_row.get('error')}",
                        "batch/rounds.csv",
                        {"row_key": f"round={self.batch_row.get('round')}"},
                    )
                )
        evidence.extend(verdict_evidence)

        # ---- guarantee at least one evidence per top-level claim ---------
        def has_claim(claim_id: str) -> bool:
            return any(
                item.get("claim_id") == claim_id and item.get("metric_id") is None
                for item in evidence
            )

        for claim_id in ("process_finished", "mission_achieved", "verdict_status"):
            if has_claim(claim_id):
                continue
            fallback = self._fallback_claim_evidence(claim_id)
            if fallback is not None:
                evidence.append(fallback)

        return self._normalize_evidence(evidence)

    def _final_telemetry_blue_rows(self) -> List[Dict[str, Any]]:
        """Return deterministic blue rows from the last telemetry frame."""
        if not self.telemetry_rows or not self.telemetry_header:
            return []
        valid_frames = [
            _safe_int(row.get("frame_seq"))
            for row in self.telemetry_rows
            if _safe_int(row.get("frame_seq")) is not None
        ]
        if not valid_frames:
            return []
        max_frame = max(valid_frames)
        seen_platforms: Set[str] = set()
        result: List[Dict[str, Any]] = []
        sorted_rows = sorted(
            self.telemetry_rows,
            key=lambda row: (
                _sort_int(row.get("record_seq")),
                _sort_int(row.get("frame_seq")),
                _sort_int(row.get("platform_index")),
                _sort_text(row.get("platform_name")),
            ),
        )
        for row in sorted_rows:
            if _safe_int(row.get("frame_seq")) != max_frame:
                continue
            if row.get("side") != "BLUE":
                continue
            platform_name = row.get("platform_name")
            if not isinstance(platform_name, str) or platform_name in seen_platforms:
                continue
            seen_platforms.add(platform_name)
            result.append(row)
        result.sort(key=lambda row: _sort_text(row.get("platform_name")))
        return result

    @staticmethod
    def _normalize_evidence(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        deduped: Dict[str, Dict[str, Any]] = {}
        for entry in entries:
            if entry is None:
                continue
            key = _canonical_json(entry)
            deduped.setdefault(key, entry)

        def sort_key(item: Dict[str, Any]) -> Tuple[Any, ...]:
            record_seq = item.get("record_seq")
            event_seq = item.get("event_seq")
            locator = item.get("locator")
            locator_json = (
                _canonical_json(locator) if locator is not None else "null"
            )
            return (
                str(item.get("claim_id") or ""),
                str(item.get("metric_id") or ""),
                str(item.get("file") or ""),
                record_seq is None,
                record_seq if _is_int(record_seq) else 0,
                event_seq is None,
                event_seq if _is_int(event_seq) else 0,
                locator_json,
                str(item.get("claim") or ""),
            )

        return sorted(deduped.values(), key=sort_key)

    # -- internal contract self-check --------------------------------------

    def _validate_report(self, report: Dict[str, Any]) -> None:
        """Check runtime invariants from doc §3.6 (not a JSON-Schema engine)."""
        if report.get("schema") != SCHEMA_ID:
            raise ValueError("schema const mismatch")
        if report.get("scenario_version") != SCENARIO_VERSION:
            raise ValueError("scenario_version const mismatch")
        if report.get("verdict_status") not in VERDICT_ENUM:
            raise ValueError("invalid verdict_status")
        metrics = report.get("metrics")
        metrics_status = report.get("metrics_status")
        if not isinstance(metrics, dict) or not isinstance(metrics_status, dict):
            raise ValueError("metrics/metrics_status must be objects")
        if set(metrics.keys()) != set(METRIC_KEYS):
            raise ValueError("metrics keys mismatch")
        if set(metrics_status.keys()) != set(metrics.keys()):
            raise ValueError("metrics_status keys must match metrics keys")
        for key, value in metrics.items():
            state = metrics_status[key]
            if state not in ("ok", "not_applicable", "not_available"):
                raise ValueError(f"invalid metrics_status for {key}")
            if state == "ok":
                if not _is_number(value):
                    raise ValueError(f"{key} must be numeric when status=ok")
            elif value is not None:
                raise ValueError(f"{key} must be null when status={state}")

        evidence = report.get("evidence_refs")
        if not isinstance(evidence, list):
            raise ValueError("evidence_refs must be an array")
        for claim_id in ("process_finished", "mission_achieved", "verdict_status"):
            if not any(
                item.get("claim_id") == claim_id and item.get("metric_id") is None
                for item in evidence
            ):
                # Only allow an empty claim evidence when there is literally no
                # readable record to reference (all core files absent/unreadable).
                if self._fallback_claim_evidence(claim_id) is not None:
                    raise ValueError(f"missing evidence for {claim_id}")
        for key, value in metrics.items():
            if value is not None:
                if not any(item.get("metric_id") == key for item in evidence):
                    raise ValueError(f"missing evidence for metric {key}")

        self._validate_evidence_references(evidence)

        # Must be JSON-serializable without NaN/Infinity (also checks floats).
        json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False)

    @staticmethod
    def _field_path_exists(obj: Any, dotted: str) -> bool:
        cur = obj
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return False
            cur = cur[part]
        return True

    def _validate_evidence_references(
        self, evidence: List[Dict[str, Any]]
    ) -> None:
        """Ensure every evidence_ref points to an existing file and record."""
        path_by_file = {
            "raw/events.jsonl": self.raw_dir / "events.jsonl",
            "raw/manifest.json": self.raw_dir / "manifest.json",
            "raw/telemetry.csv": self.raw_dir / "telemetry.csv",
            "raw/mission_state.jsonl": self.raw_dir / "mission_state.jsonl",
            "batch/rounds.csv": self.run_dir.parent / "rounds.csv",
            "batch/summary.json": self.run_dir.parent / "summary.json",
        }
        for item in evidence:
            if not isinstance(item, dict):
                raise ValueError("evidence_refs entries must be objects")
            file_name = item.get("file")
            path = path_by_file.get(file_name)
            if path is None or not path.is_file():
                raise ValueError(f"evidence references nonexistent file: {file_name}")
            locator = item.get("locator") if isinstance(item.get("locator"), dict) else {}
            if file_name == "raw/events.jsonl":
                if self.events is None:
                    raise ValueError("events evidence without parsed events")
                if not any(
                    e.get("record_seq") == item.get("record_seq")
                    and e.get("event_seq") == item.get("event_seq")
                    for e in self.events
                ):
                    raise ValueError("evidence references nonexistent event record")
            elif file_name == "raw/mission_state.jsonl":
                line_no = locator.get("line_no")
                match = next(
                    (obj for n, obj in self.mission_state_lines if n == line_no), None
                )
                if match is None:
                    raise ValueError("evidence references nonexistent mission_state line")
                event_seq = locator.get("event_seq")
                if event_seq is not None:
                    events_new = match.get("events_new")
                    if not isinstance(events_new, list) or not any(
                        isinstance(ev, dict) and ev.get("seq") == event_seq
                        for ev in events_new
                    ):
                        raise ValueError(
                            "evidence references nonexistent mission_state event_seq"
                        )
            elif file_name == "raw/manifest.json":
                if not isinstance(self.manifest, dict):
                    raise ValueError("manifest evidence without parsed manifest")
                field_path = locator.get("field_path")
                if not isinstance(field_path, str) or not self._field_path_exists(
                    self.manifest, field_path
                ):
                    raise ValueError("evidence references nonexistent manifest field")
            elif file_name == "raw/telemetry.csv":
                if not self.telemetry_rows:
                    raise ValueError("telemetry evidence without parsed rows")
                frame_seq = locator.get("frame_seq")
                platform_name = locator.get("platform_name")
                if not any(
                    _safe_int(r.get("record_seq")) == item.get("record_seq")
                    and _safe_int(r.get("frame_seq")) == frame_seq
                    and r.get("platform_name") == platform_name
                    for r in self.telemetry_rows
                ):
                    raise ValueError("evidence references nonexistent telemetry row")
            elif file_name == "batch/rounds.csv":
                if not self.batch_rows:
                    raise ValueError("batch rounds evidence without parsed rows")
                row_key = locator.get("row_key")
                if not isinstance(row_key, str) or not any(
                    f"round={row.get('round')}" == row_key
                    for row in self.batch_rows
                ):
                    raise ValueError("evidence references nonexistent rounds.csv row")
            elif file_name == "batch/summary.json":
                if not isinstance(self.batch_summary, dict):
                    raise ValueError("summary evidence without parsed summary")
                field_path = locator.get("field_path")
                if not isinstance(field_path, str) or not self._field_path_exists(
                    self.batch_summary, field_path
                ):
                    raise ValueError("evidence references nonexistent summary field")

    # -- public entry point -------------------------------------------------

    def evaluate(self) -> Dict[str, Any]:
        self._load_manifest()
        self._load_events()
        self._load_telemetry()
        self._load_mission_state()
        self._load_batch_metadata()
        self._check_run_id_consistency()
        self._finalize_missing_records()
        self._prepare_common_data()
        self.run_id = self._resolve_run_id()

        metrics, status, details = self._compute_metrics()
        process_finished = self._compute_process_finished()
        mission_achieved, verdict = self._decide_verdict(
            process_finished, metrics, status
        )
        evidence = self._build_evidence(
            details,
            process_finished,
            mission_achieved,
            verdict,
            metrics,
            status,
        )

        report: Dict[str, Any] = {
            "schema": SCHEMA_ID,
            "run_id": self.run_id,
            "scenario_version": SCENARIO_VERSION,
            "process_finished": process_finished,
            "mission_achieved": mission_achieved,
            "verdict_status": verdict,
            "missing_records": self.missing_records,
            "metrics": metrics,
            "metrics_status": status,
            "evidence_refs": evidence,
        }
        self._validate_report(report)
        return report


# ---------------------------------------------------------------------------
# Batch aggregation
# ---------------------------------------------------------------------------


def _discover_round_dirs(batch_dir: Path) -> List[Tuple[str, Path]]:
    rounds: List[Tuple[int, str, Path]] = []
    if not batch_dir.is_dir():
        return []
    for child in batch_dir.iterdir():
        if not child.is_dir():
            continue
        match = re.fullmatch(r"round_(\d+)", child.name)
        if match:
            rounds.append((int(match.group(1)), child.name, child))
    rounds.sort(key=lambda item: (item[0], item[1]))
    return [(name, path) for _, name, path in rounds]


def _resolve_batch_id(batch_dir: Path) -> str:
    summary_path = batch_dir / "summary.json"
    if summary_path.is_file():
        try:
            obj = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                batch_id = obj.get("batch_id")
                if isinstance(batch_id, str) and batch_id.strip():
                    return batch_id.strip()
        except (OSError, ValueError):
            pass
    name = batch_dir.name
    if name.startswith("测试数据_"):
        return name[len("测试数据_"):]
    return name


def _round_failure_summary(report: Dict[str, Any]) -> str:
    missing = report.get("missing_records") or []
    if missing:
        details: List[str] = []
        for record in missing:
            if not isinstance(record, dict):
                continue
            bits = ",".join(str(item) for item in (record.get("missing") or []))
            details.append(
                f"{record.get('file', '')}:{record.get('code', '')}({bits})"
            )
        if details:
            return "missing_records: " + "; ".join(details)
    verdict = report.get("verdict_status")
    if verdict == "ABORTED":
        return "ABORTED"
    if verdict == "FAIL":
        reasons: List[str] = []
        metrics = report.get("metrics") if isinstance(report.get("metrics"), dict) else {}
        red = metrics.get("red_nodes_destroyed_ratio")
        if _is_number(red) and float(red) < 1.0:
            reasons.append(f"red_nodes_destroyed_ratio={red}")
        roe = metrics.get("roe_violations")
        if _is_number(roe) and float(roe) > 0.0:
            reasons.append(f"roe_violations={roe}")
        if not reasons:
            reasons.append("mission_achieved=false")
        return "; ".join(reasons)
    if verdict == "INCONCLUSIVE_MISSING_DATA":
        return "INCONCLUSIVE_MISSING_DATA"
    return str(verdict)


def _metric_summary_stats(
    reports: List[Dict[str, Any]], key: str
) -> Dict[str, Any]:
    values: List[Any] = []
    for report in reports:
        metrics = report.get("metrics")
        if not isinstance(metrics, dict):
            continue
        value = metrics.get(key)
        if _is_number(value):
            values.append(value)
    if not values:
        return {"mean": None, "min": None, "max": None, "valid_rounds": 0}
    total = sum(Decimal(str(value)) for value in values)
    mean = (total / Decimal(len(values))).quantize(
        Decimal("0.000001"), rounding=ROUND_HALF_UP
    )
    mean_value = float(mean)
    if mean_value == 0.0:
        mean_value = 0.0
    return {
        "mean": mean_value,
        "min": min(values),
        "max": max(values),
        "valid_rounds": len(values),
    }


def evaluate_batch(batch_dir: Path) -> Dict[str, Any]:
    batch_dir = Path(batch_dir)
    round_dirs = _discover_round_dirs(batch_dir)
    if not round_dirs:
        raise ValueError("no round_XX directories found in batch_dir")

    reports: List[Dict[str, Any]] = []
    round_rows: List[Dict[str, Any]] = []
    failed_rounds: List[Dict[str, Any]] = []
    for round_name, round_dir in round_dirs:
        report = R04Evaluator(round_dir).evaluate()
        reports.append(report)
        metrics = report.get("metrics") if isinstance(report.get("metrics"), dict) else {}
        row: Dict[str, Any] = {
            "round": round_name,
            "run_id": report.get("run_id"),
            "process_finished": report.get("process_finished"),
            "mission_achieved": report.get("mission_achieved"),
            "verdict_status": report.get("verdict_status"),
            "red_nodes_destroyed_ratio": metrics.get("red_nodes_destroyed_ratio"),
            "blue_survivors": metrics.get("blue_survivors"),
            "weapon_hit_rate": metrics.get("weapon_hit_rate"),
            "roe_violations": metrics.get("roe_violations"),
            "blue_loss_rate": metrics.get("blue_loss_rate"),
            "single_target_ammo": metrics.get("single_target_ammo"),
            "missing_records_count": len(report.get("missing_records") or []),
        }
        round_rows.append(row)
        if report.get("verdict_status") != "PASS":
            failed_rounds.append(
                {
                    "round": round_name,
                    "run_id": report.get("run_id"),
                    "verdict_status": report.get("verdict_status"),
                    "missing_records": report.get("missing_records") or [],
                    "summary": _round_failure_summary(report),
                }
            )

    verdict_counts: Dict[str, int] = {key: 0 for key in VERDICT_ENUM}
    for report in reports:
        verdict = report.get("verdict_status")
        if verdict in verdict_counts:
            verdict_counts[verdict] += 1
    total_rounds = len(reports)
    metrics_summary = {
        key: _metric_summary_stats(reports, key) for key in BATCH_STAT_METRICS
    }
    roe_total = 0
    for report in reports:
        metrics = report.get("metrics") if isinstance(report.get("metrics"), dict) else {}
        roe = metrics.get("roe_violations")
        if _is_int(roe):
            roe_total += roe
    metrics_summary["roe_violations_total"] = roe_total

    return {
        "schema": BATCH_SCHEMA_ID,
        "batch_id": _resolve_batch_id(batch_dir),
        "total_rounds": total_rounds,
        "verdict_counts": verdict_counts,
        "pass_rate": _round_ratio(verdict_counts["PASS"], total_rounds),
        "metrics_summary": metrics_summary,
        "failed_rounds": failed_rounds,
        "rounds": round_rows,
    }


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _write_batch_csv(summary: Dict[str, Any], out_path: Path) -> None:
    out_path = Path(out_path)
    if out_path.parent and str(out_path.parent) not in ("", "."):
        out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=list(BATCH_ROUND_FIELDS),
            lineterminator="\n",
        )
        writer.writeheader()
        for row in summary.get("rounds", []):
            writer.writerow(
                {field: _csv_cell(row.get(field)) for field in BATCH_ROUND_FIELDS}
            )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "R04 offline task evaluator for cluster_sead_aw "
            "(single-round pastar.eval.report.v1 JSON or --batch summary)."
        )
    )
    parser.add_argument(
        "run_dir",
        nargs="?",
        type=Path,
        help="Single-round directory containing raw/ (e.g. .../round_01).",
    )
    parser.add_argument(
        "--batch",
        type=Path,
        metavar="BATCH_DIR",
        help="Batch directory containing round_XX/ directories.",
    )
    parser.add_argument(
        "--out",
        required=True,
        type=Path,
        help="Output path for eval_report.json or batch_eval_summary.json.",
    )
    parser.add_argument(
        "--csv",
        type=Path,
        help="Output path for batch summary CSV (required with --batch).",
    )
    return parser.parse_args(argv)


def _write_report(report: Dict[str, Any], out_path: Path) -> None:
    out_path = Path(out_path)
    if out_path.parent and str(out_path.parent) not in ("", "."):
        out_path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        json.dumps(
            report,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )
    # Use LF explicitly so the output is byte-identical across platforms.
    with out_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    if args.batch is not None:
        if args.run_dir is not None:
            print(
                "error: --batch cannot be combined with run_dir",
                file=sys.stderr,
            )
            return 2
        if args.csv is None:
            print("error: --csv is required with --batch", file=sys.stderr)
            return 2
        batch_dir = Path(args.batch)
        if not batch_dir.is_dir():
            print(
                f"error: batch_dir is not a directory: {batch_dir}",
                file=sys.stderr,
            )
            return 2
        try:
            summary = evaluate_batch(batch_dir)
            _write_report(summary, Path(args.out))
            _write_batch_csv(summary, Path(args.csv))
        except Exception as exc:  # noqa: BLE001 - CLI boundary error reporting
            print(
                f"error: failed to evaluate batch {batch_dir}: {exc}",
                file=sys.stderr,
            )
            return 1
        return 0

    if args.csv is not None:
        print("error: --csv is only valid with --batch", file=sys.stderr)
        return 2
    if args.run_dir is None:
        print(
            "error: run_dir is required unless --batch is used",
            file=sys.stderr,
        )
        return 2
    run_dir = Path(args.run_dir)
    if not run_dir.is_dir():
        print(f"error: run_dir is not a directory: {run_dir}", file=sys.stderr)
        return 2

    try:
        evaluator = R04Evaluator(run_dir)
        report = evaluator.evaluate()
        _write_report(report, Path(args.out))
    except Exception as exc:  # noqa: BLE001 - CLI boundary error reporting
        print(f"error: failed to evaluate {run_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
