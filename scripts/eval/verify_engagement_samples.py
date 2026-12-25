#!/usr/bin/env python3
"""I09 交付 2 交战裁决样例核对逻辑（Python 标准库，无第三方依赖）。

核对对象（默认同目录）：
  - engagement_sample_normal.json         正常可追溯样例（应通过）
  - engagement_sample_missing_source.json 缺少来源异常样例（应显式标出缺项）

默认输入（按仓库目录结构）：
  - 样本目录：tests/fixtures/i09_samples
  - 模型能力清单：docs/i09/model_capability_registry.json
  - 本地回归数据：../local_regression/测试数据_batch_20261222T045917Z_7f0819
可通过 --samples-dir、--registry、--batch-root 或环境变量 R04_BATCH_DIR 指定输入位置。
核对内容：样例必需字段、交战阶段顺序、跨记录一致性、model_version 登记校验，
以及正常样例 raw_record 与批次 events.jsonl 的 source_file/source_line_no 回查。
输出：stdout 打印 JSON 报告；必要输入缺失、核对未执行或预期不满足时退出码 1。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

REQUIRED_RECORD_FIELDS = [
    "run_id",
    "model_version",
    "source_file",
    "record_seq",
    "engagement_serial",
]
POSITIVE_INT_FIELDS = {"record_seq", "engagement_serial"}
CORE_EVENT_TYPES = ("FIRED", "HIT", "MISSED", "TERMINATED", "KILLED")


def _field_problem(field: str, value) -> str | None:
    if value is None:
        return "null_value"
    if isinstance(value, str) and not value.strip():
        return "empty_value"
    if field in POSITIVE_INT_FIELDS:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            return "invalid_value"
    return None


def _load_known_versions(
    registry_path: Path | None,
) -> tuple[set[str], str | None]:
    if registry_path is None or not registry_path.is_file():
        return set(), "registry_not_found"
    try:
        data = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set(), "registry_parse_error"
    if not isinstance(data, dict):
        return set(), "registry_not_object"
    versions: set[str] = set()
    for model in data.get("models") or []:
        if not isinstance(model, dict):
            continue
        version = model.get("model_version")
        if isinstance(version, str) and version.strip():
            versions.add(version)
    if not versions:
        return set(), "registry_has_no_model_versions"
    return versions, None


def _display_path(path: Path, base: Path) -> str:
    """Return a portable relative path for report output."""
    try:
        return Path(os.path.relpath(path, base)).as_posix()
    except (OSError, ValueError):
        return path.name


def _check_sequence(eng: dict) -> list[dict]:
    errors: list[dict] = []
    eng_serial = eng.get("engagement_serial")
    records = eng.get("records")
    if not isinstance(records, list):
        return [{"engagement_serial": eng_serial, "error": "records_missing_or_not_list"}]

    event_types: list[str] = []
    for rec in records:
        if isinstance(rec, dict):
            et = rec.get("event_type") or rec.get("stage")
            if isinstance(et, str) and et:
                event_types.append(et)

    core = [et for et in event_types if et in CORE_EVENT_TYPES]
    outcome = str(eng.get("outcome_json") or "").upper()

    declared = eng.get("core_stage_sequence")
    if isinstance(declared, list):
        missing_stages = [stage for stage in declared if stage not in event_types]
        if missing_stages:
            errors.append({
                "engagement_serial": eng_serial,
                "error": "declared_core_stage_missing",
                "missing_stages": missing_stages,
                "event_types": event_types,
            })

    if not core or core[0] != "FIRED":
        errors.append({
            "engagement_serial": eng_serial,
            "error": "missing_leading_FIRED",
            "event_types": event_types,
        })
        return errors

    def idx(event_type: str) -> int:
        return core.index(event_type) if event_type in core else -1

    if outcome == "KILLED":
        if idx("HIT") < 0 or idx("KILLED") < 0:
            errors.append({
                "engagement_serial": eng_serial,
                "error": "KILLED_outcome_requires_HIT_and_KILLED",
                "event_types": event_types,
            })
        else:
            if not (idx("FIRED") < idx("HIT") < idx("KILLED")):
                errors.append({
                    "engagement_serial": eng_serial,
                    "error": "KILLED_stage_order_violation",
                    "event_types": event_types,
                })
            if idx("TERMINATED") >= 0 and not (idx("HIT") < idx("TERMINATED")):
                errors.append({
                    "engagement_serial": eng_serial,
                    "error": "TERMINATED_before_HIT",
                    "event_types": event_types,
                })
    elif outcome == "MISSED":
        if idx("MISSED") < 0:
            errors.append({
                "engagement_serial": eng_serial,
                "error": "MISSED_outcome_requires_MISSED_event",
                "event_types": event_types,
            })
        else:
            if not (idx("FIRED") < idx("MISSED")):
                errors.append({
                    "engagement_serial": eng_serial,
                    "error": "MISSED_before_FIRED",
                    "event_types": event_types,
                })
            if idx("TERMINATED") >= 0 and not (idx("MISSED") < idx("TERMINATED")):
                errors.append({
                    "engagement_serial": eng_serial,
                    "error": "TERMINATED_before_MISSED",
                    "event_types": event_types,
                })
    else:
        if not ((idx("HIT") >= 0 and idx("KILLED") >= 0) or idx("MISSED") >= 0):
            errors.append({
                "engagement_serial": eng_serial,
                "error": "incomplete_engagement_sequence",
                "event_types": event_types,
            })
    return errors


def check_sample(sample: dict, known_versions: set[str]) -> dict:
    missing_fields: list[dict] = []
    sequence_errors: list[dict] = []
    consistency_errors: list[dict] = []
    unknown_model_versions: list[dict] = []

    engagements = sample.get("engagements")
    if not isinstance(engagements, list):
        sequence_errors.append({"engagement_serial": None, "error": "engagements_missing_or_not_list"})
        engagements = []

    total_records = 0
    for eng in engagements:
        if not isinstance(eng, dict):
            sequence_errors.append({"engagement_serial": None, "error": "engagement_not_object"})
            continue
        eng_serial = eng.get("engagement_serial")
        records = eng.get("records")
        if not isinstance(records, list):
            sequence_errors.append({"engagement_serial": eng_serial, "error": "records_missing_or_not_list"})
            continue

        values_by_field: dict[str, list] = {field: [] for field in REQUIRED_RECORD_FIELDS}
        for record_index, rec in enumerate(records):
            total_records += 1
            if not isinstance(rec, dict):
                sequence_errors.append({
                    "engagement_serial": eng_serial,
                    "record_index": record_index,
                    "error": "record_not_object",
                })
                continue
            record_id = str(rec.get("record_id") or f"record_{record_index}")
            for field in REQUIRED_RECORD_FIELDS:
                if field not in rec:
                    missing_fields.append({
                        "engagement_serial": eng_serial,
                        "record_index": record_index,
                        "record_id": record_id,
                        "field": field,
                        "reason": "missing_key",
                    })
                    continue
                problem = _field_problem(field, rec[field])
                if problem is not None:
                    missing_fields.append({
                        "engagement_serial": eng_serial,
                        "record_index": record_index,
                        "record_id": record_id,
                        "field": field,
                        "reason": problem,
                    })
                    continue
                values_by_field[field].append(rec[field])
                if field == "model_version" and known_versions and rec[field] not in known_versions:
                    unknown_model_versions.append({
                        "engagement_serial": eng_serial,
                        "record_index": record_index,
                        "record_id": record_id,
                        "model_version": rec[field],
                    })

            rec_serial = rec.get("engagement_serial")
            if (
                isinstance(rec_serial, int)
                and not isinstance(rec_serial, bool)
                and isinstance(eng_serial, int)
                and not isinstance(eng_serial, bool)
                and rec_serial != eng_serial
            ):
                consistency_errors.append({
                    "engagement_serial": eng_serial,
                    "record_index": record_index,
                    "record_id": record_id,
                    "field": "engagement_serial",
                    "error": "record_engagement_serial_mismatch",
                    "value": rec_serial,
                })

        for field in ("run_id", "model_version", "source_file"):
            distinct = sorted({str(value) for value in values_by_field[field]})
            if len(distinct) > 1:
                consistency_errors.append({
                    "engagement_serial": eng_serial,
                    "field": field,
                    "error": "inconsistent_values_in_engagement",
                    "values": distinct,
                })

        sequence_errors.extend(_check_sequence(eng))

    valid = not (missing_fields or sequence_errors or consistency_errors or unknown_model_versions)
    return {
        "sample_id": sample.get("sample_id"),
        "sample_type": sample.get("sample_type"),
        "record_count": total_records,
        "engagement_count": len(engagements),
        "valid": valid,
        "missing_source_fields": missing_fields,
        "sequence_errors": sequence_errors,
        "consistency_errors": consistency_errors,
        "unknown_model_versions": unknown_model_versions,
        "checked_required_fields": REQUIRED_RECORD_FIELDS,
    }


def verify_source_traceability(
    sample: dict, batch_root: Path | None, base_dir: Path
) -> dict:
    """Check raw_record against batch_root/source_file at source_line_no (normal sample only)."""
    result = {
        "checked": False,
        "batch_root": (
            _display_path(batch_root, base_dir) if batch_root is not None else ""
        ),
        "records_checked": 0,
        "all_match": False,
        "mismatches": [],
    }
    if batch_root is None or not batch_root.is_dir():
        result["error"] = "batch_root_not_found"
        result["note"] = "batch_root not provided or not found; source file traceability not checked"
        return result

    result["checked"] = True
    mismatches: list[dict] = []
    checked = 0
    for eng in sample.get("engagements") or []:
        for rec in eng.get("records") or []:
            if not isinstance(rec, dict):
                continue
            source_file = rec.get("source_file")
            line_no = rec.get("source_line_no")
            raw_record = rec.get("raw_record")
            if not isinstance(source_file, str) or not source_file or not isinstance(line_no, int) or raw_record is None:
                mismatches.append({
                    "record_id": rec.get("record_id"),
                    "error": "missing_source_file_line_or_raw_record",
                })
                continue
            path = batch_root / source_file
            if not path.is_file():
                mismatches.append({
                    "record_id": rec.get("record_id"),
                    "source_file": source_file,
                    "error": "source_file_not_found",
                })
                continue
            lines = path.read_text(encoding="utf-8").splitlines()
            if not (1 <= line_no <= len(lines)):
                mismatches.append({
                    "record_id": rec.get("record_id"),
                    "source_file": source_file,
                    "source_line_no": line_no,
                    "error": "source_line_out_of_range",
                })
                continue
            try:
                actual = json.loads(lines[line_no - 1])
            except ValueError:
                mismatches.append({
                    "record_id": rec.get("record_id"),
                    "source_file": source_file,
                    "source_line_no": line_no,
                    "error": "source_line_not_json",
                })
                continue
            checked += 1
            if actual != raw_record:
                mismatches.append({
                    "record_id": rec.get("record_id"),
                    "source_file": source_file,
                    "source_line_no": line_no,
                    "error": "raw_record_mismatch",
                })
                continue
            checks = [
                ("run_id", actual.get("run_id"), rec.get("run_id")),
                ("record_seq", actual.get("record_seq"), rec.get("record_seq")),
                ("event_seq", actual.get("event_seq"), rec.get("event_seq")),
                ("engagement_serial", (actual.get("payload") or {}).get("engagement_serial"), rec.get("engagement_serial")),
            ]
            for field, expected, presented in checks:
                if expected != presented:
                    mismatches.append({
                        "record_id": rec.get("record_id"),
                        "source_file": source_file,
                        "source_line_no": line_no,
                        "error": "field_mismatch",
                        "field": field,
                        "source_value": expected,
                        "sample_value": presented,
                    })
    result["records_checked"] = checked
    result["mismatches"] = mismatches
    result["all_match"] = checked > 0 and not mismatches
    return result


def _normalize_findings(items: list[dict], keys: tuple[str, ...]) -> list[tuple]:
    return [tuple(item.get(key) for key in keys) for item in items]


def _expected_block(sample: dict) -> dict | None:
    if isinstance(sample.get("expected_check"), dict):
        return sample["expected_check"]
    if isinstance(sample.get("expected_verification"), dict):
        return sample["expected_verification"]
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify I09 engagement samples.")
    parser.add_argument("--samples-dir", default=None)
    parser.add_argument("--registry", default=None)
    parser.add_argument("--batch-root", default=None)
    args = parser.parse_args()

    samples_dir = (
        Path(args.samples_dir).resolve()
        if args.samples_dir
        else REPO_ROOT / "tests" / "fixtures" / "i09_samples"
    )
    if args.registry:
        registry_path = Path(args.registry).resolve()
    else:
        registry_path = REPO_ROOT / "docs" / "i09" / "model_capability_registry.json"
    if args.batch_root:
        batch_root = Path(args.batch_root).resolve()
    else:
        env_batch = os.environ.get("R04_BATCH_DIR")
        if env_batch:
            batch_root = Path(env_batch).resolve()
        else:
            batch_candidates = [
                REPO_ROOT.parent / "local_regression" / "测试数据_batch_20261222T045917Z_7f0819",
                REPO_ROOT.parent / "测试数据_batch_20261222T045917Z_7f0819",
            ]
            batch_root = next(
                (p for p in batch_candidates if p.is_dir()), batch_candidates[0]
            )

    known_versions, registry_error = _load_known_versions(registry_path)
    input_errors: list[dict] = []
    if not samples_dir.is_dir():
        input_errors.append({"input": "samples_dir", "error": "samples_dir_not_found"})
    if registry_error:
        input_errors.append({
            "input": "registry",
            "file": _display_path(registry_path, REPO_ROOT),
            "error": registry_error,
        })
    if not batch_root.is_dir():
        input_errors.append({
            "input": "batch_root",
            "file": _display_path(batch_root, REPO_ROOT),
            "error": "batch_root_not_found",
        })

    sample_files = [
        samples_dir / "engagement_sample_normal.json",
        samples_dir / "engagement_sample_missing_source.json",
    ]
    sample_reports: list[dict] = []
    all_expectations_met = not input_errors

    missing_keys = ("engagement_serial", "record_index", "record_id", "field", "reason")
    for file_path in sample_files:
        if not file_path.is_file():
            sample_reports.append({
                "file": _display_path(file_path, samples_dir),
                "error": "file_not_found",
                "matched": False,
            })
            all_expectations_met = False
            continue
        sample = json.loads(file_path.read_text(encoding="utf-8"))
        report = check_sample(sample, known_versions)
        report["file"] = _display_path(file_path, samples_dir)

        if sample.get("sample_type") == "normal_traceable":
            report["source_traceability"] = verify_source_traceability(
                sample, batch_root, REPO_ROOT
            )
            if not report["source_traceability"]["checked"]:
                all_expectations_met = False
            elif not report["source_traceability"]["all_match"]:
                all_expectations_met = False

        expected = _expected_block(sample)
        if expected is not None:
            expected_pass = bool(expected.get("should_pass"))
            expected_missing = expected.get("expected_missing_fields") or []
            expected_seq = expected.get("expected_sequence_errors") or []
            expected_consistency = expected.get("expected_consistency_errors") or []
            expected_unknown = expected.get("expected_unknown_model_versions") or []

            pass_matches = report["valid"] == expected_pass
            missing_matches = _normalize_findings(report["missing_source_fields"], missing_keys) == _normalize_findings(expected_missing, missing_keys)
            seq_matches = _normalize_findings(report["sequence_errors"], ("engagement_serial", "error")) == _normalize_findings(expected_seq, ("engagement_serial", "error"))
            consistency_matches = _normalize_findings(report["consistency_errors"], ("engagement_serial", "field", "error")) == _normalize_findings(expected_consistency, ("engagement_serial", "field", "error"))
            unknown_matches = _normalize_findings(report["unknown_model_versions"], ("engagement_serial", "record_id", "model_version")) == _normalize_findings(expected_unknown, ("engagement_serial", "record_id", "model_version"))
            matched = all([pass_matches, missing_matches, seq_matches, consistency_matches, unknown_matches])
            report["expected_check"] = {
                "should_pass": expected_pass,
                "valid_matches_expected": pass_matches,
                "missing_fields_match_expected": missing_matches,
                "sequence_errors_match_expected": seq_matches,
                "consistency_errors_match_expected": consistency_matches,
                "unknown_model_versions_match_expected": unknown_matches,
                "matched": matched,
            }
            if not matched:
                all_expectations_met = False
        else:
            report["expected_check"] = {"paired_expectation": None, "matched": None}
            if not report["valid"]:
                all_expectations_met = False

        sample_reports.append(report)

    normal_report = next((r for r in sample_reports if r.get("sample_type") == "normal_traceable"), {})
    anomaly_report = next((r for r in sample_reports if r.get("sample_type") == "missing_source_anomaly"), {})
    if not normal_report or not anomaly_report:
        all_expectations_met = False
    output = {
        "schema_version": "1.0",
        "document_type": "engagement_sample_verification_report",
        "generated_at": date.today().isoformat(),
        "checker": "verify_engagement_samples.py",
        "registry_file": _display_path(registry_path, REPO_ROOT),
        "registry_versions_loaded": sorted(known_versions),
        "input_errors": input_errors,
        "samples": sample_reports,
        "summary": {
            "all_expectations_met": all_expectations_met,
            "normal_sample_valid": normal_report.get("valid"),
            "normal_source_traceability_all_match": (normal_report.get("source_traceability") or {}).get("all_match"),
            "missing_source_sample_flagged_count": len(anomaly_report.get("missing_source_fields", [])),
        },
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if all_expectations_met else 1


if __name__ == "__main__":
    sys.exit(main())
