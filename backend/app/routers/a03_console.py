"""A03 综合显控与外部智能体接入薄 REST 接口。

优先复用 A04 只读查询内核（backend/app/a04_query_service.py）：
- 当配置了 AEROWEAVER_A04_RAW_ROOT 或 AEROWEAVER_A04_FIXTURE（及 AEROWEAVER_A04_TOKENS）时，
  /api/a03/entity-state 与 /api/a03/receipt 直接转发至 a04_query_service；
- 未配置 A04 环境变量时自动回退至离线自测样包（tests/fixtures/a03_console_sample.json），
  确保零配置开箱可演示、契约单测 100% 通过。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from app import a04_query_service
from app.routers.common import jsonify

router = APIRouter()

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_FIXTURE = _REPO_ROOT / "tests" / "fixtures" / "a03_console_sample.json"


def _fixture_path() -> Path:
    override = os.getenv("AEROWEAVER_A03_SAMPLE_PATH", "").strip()
    return Path(override) if override else _DEFAULT_FIXTURE


def _a04_mode() -> str | None:
    """Return active A04 kernel mode ('a04_raw_root' | 'a04_fixture') or None for offline fallback."""
    tokens = os.getenv("AEROWEAVER_A04_TOKENS", "").strip()
    if not tokens:
        return None
    if os.getenv("AEROWEAVER_A04_RAW_ROOT", "").strip():
        return "a04_raw_root"
    if os.getenv("AEROWEAVER_A04_FIXTURE", "").strip():
        return "a04_fixture"
    return None


def _first_a04_token() -> str:
    for item in os.getenv("AEROWEAVER_A04_TOKENS", "").split(","):
        tok = item.strip()
        if tok:
            return tok
    return ""


_PLATFORM_TO_UAV = {
    "B_ISR1": "UAV_1",
    "B_AR-UAV1": "UAV_2",
    "B_AR-UAV2": "UAV_3",
    "B_AR-UAV3": "UAV_4",
    "B_AR-UAV4": "UAV_5",
    "B_AR-UAV5": "UAV_6",
    "B_TRK1": "UAV_7",
    "B_TRK2": "UAV_8",
}


def _platform_index_map(raw_dir: Path) -> dict[int, str]:
    """Read initial telemetry.csv rows to map platform_index -> UAV_x."""
    mapping: dict[int, str] = {}
    telem = raw_dir / "telemetry.csv"
    if not telem.is_file():
        return mapping
    try:
        import csv
        with telem.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for idx, row in enumerate(reader):
                if idx > 80 or len(mapping) >= 13:
                    break
                pidx_raw = row.get("platform_index")
                pname = str(row.get("platform_name") or "").strip()
                if pidx_raw is None or not pname:
                    continue
                try:
                    pidx = int(pidx_raw)
                except ValueError:
                    continue
                if pidx not in mapping:
                    mapping[pidx] = _PLATFORM_TO_UAV.get(pname, pname)
    except Exception:
        pass
    return mapping


def _discover_latest_raw_run(raw_root_str: str) -> tuple[str, list[dict[str, Any]]]:
    """Find the newest run_id and up to 8 valid control_result receipt options under raw_root."""
    root = Path(raw_root_str)
    if not root.is_absolute():
        root = (_REPO_ROOT / root).resolve()
    if not root.is_dir():
        return "", []

    manifests = sorted(
        root.rglob("manifest.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for mf in manifests:
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            continue
        run_id = str(meta.get("run_id") or "").strip()
        if not run_id:
            continue
        pidx_map = _platform_index_map(mf.parent)
        receipt_options: list[dict[str, Any]] = []
        events_file = mf.parent / "events.jsonl"
        if events_file.is_file():
            seen_ids: set[str] = set()
            try:
                with events_file.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        if len(receipt_options) >= 8:
                            break
                        if '"aei.afsim.control_result.v1"' not in line:
                            continue
                        row = json.loads(line)
                        if row.get("schema") != "aei.afsim.control_result.v1":
                            continue
                        payload = row.get("payload") if isinstance(row.get("payload"), dict) else row
                        cid = str(payload.get("command_id") or payload.get("request_id") or "").strip()
                        if not cid or cid in seen_ids:
                            continue
                        status = str(payload.get("status") or "").upper()
                        if status == "LEASE_RENEWED":
                            continue
                        seen_ids.add(cid)
                        pidx = payload.get("platform_index")
                        entity_id = (
                            pidx_map.get(int(pidx))
                            if pidx is not None and str(pidx).isdigit()
                            else None
                        ) or str(payload.get("robot_id") or payload.get("entity_id") or "UAV_7")
                        sim_t = row.get("sim_time_s")
                        receipt_options.append({
                            "request_id": cid,
                            "entity_id": entity_id,
                            "action": str(payload.get("mode") or "WAYPOINT"),
                            "status": status or "APPLIED",
                            "effective_sim_time_s": round(float(sim_t), 1) if sim_t is not None else None,
                        })
            except Exception:
                pass
        return run_id, receipt_options
    return "", []


def _load_sample() -> dict[str, Any]:
    path = _fixture_path()
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _allowed_tokens(sample: dict[str, Any]) -> set[str]:
    tokens = sample.get("tokens") or {}
    return {
        str(tokens.get(k) or "").strip()
        for k in ("authorized", "agent")
        if str(tokens.get(k) or "").strip()
    }


def _check_token(sample: dict[str, Any], token: str) -> dict[str, Any] | None:
    allowed = _allowed_tokens(sample)
    if str(token or "").strip() not in allowed:
        return {
            "ok": False,
            "code": "UNAUTHORIZED",
            "data": None,
            "message": "Token 无效或无权访问该运行查询资源",
        }
    return None


@router.get(
    "/api/a03/manifest",
    tags=["A03 / A04 综合显控与查询"],
    summary="获取当前运行清单与外部智能体服务列表",
)
def api_a03_manifest():
    """返回当前 run_id、数据源模式（真实运行包/离线样包）、外部 MCP 智能体清单、可选实体/回执列表及跨模块外链模板。"""
    sample = _load_sample()
    a04_mode = _a04_mode()
    entities = []
    for eid, entry in (sample.get("entities") or {}).items():
        versions = list((entry.get("versions") or {}).keys())
        entities.append({
            "entity_id": eid,
            "platform": entry.get("platform", ""),
            "group_id": entry.get("group_id", ""),
            "role": entry.get("role", ""),
            "versions": versions,
        })
    receipt_options = []
    for rid, rec in (sample.get("receipts") or {}).items():
        if not isinstance(rec, dict):
            continue
        receipt_options.append({
            "request_id": rid,
            "entity_id": rec.get("entity_id", ""),
            "action": rec.get("action", ""),
            "status": rec.get("status", ""),
            "effective_sim_time_s": rec.get("effective_sim_time_s"),
        })

    run_id = sample.get("run_id", "")
    default_token = (sample.get("tokens") or {}).get("authorized", "")
    if a04_mode:
        default_token = _first_a04_token() or default_token
        if a04_mode == "a04_raw_root":
            discovered_run, discovered_receipts = _discover_latest_raw_run(
                os.getenv("AEROWEAVER_A04_RAW_ROOT", "")
            )
            if discovered_run:
                run_id = discovered_run
            if discovered_receipts:
                receipt_options = discovered_receipts

    return jsonify({
        "ok": True,
        "code": "OK",
        "source_mode": a04_mode or "offline_fixture",
        "run_id": run_id,
        "scenario_id": sample.get("scenario_id", ""),
        "links": sample.get("links") or {},
        "external_agents": sample.get("external_agents") or [],
        "entities": entities,
        "groups": list((sample.get("groups") or {}).keys()),
        "receipt_ids": [opt["request_id"] for opt in receipt_options],
        "receipt_options": receipt_options,
        "default_token": default_token,
        "unauthorized_token": (sample.get("tokens") or {}).get("unauthorized", ""),
    })


@router.get(
    "/api/a03/entity-state",
    tags=["A03 / A04 综合显控与查询"],
    summary="查询单机或编组的版本化状态与图像溯源",
)
def api_a03_entity_state(
    run_id: str = "",
    entity_id: str | None = None,
    group_id: str | None = None,
    version: str = "latest",
    token: str = "",
):
    """按运行号 + 实体编号（entity_id）或编组（group_id，二选一）查询经纬高、航速、关联图像及原始行号溯源；配置 A04 内核时自动透传查询。"""
    if _a04_mode():
        target_run = str(run_id or "").strip()
        if not target_run and _a04_mode() == "a04_raw_root":
            target_run, _ = _discover_latest_raw_run(os.getenv("AEROWEAVER_A04_RAW_ROOT", ""))
        result = a04_query_service.query_entity_state(
            target_run,
            entity_id=entity_id,
            group_id=group_id,
            version=version,
            token=token,
        )
        status_code = 403 if result.get("code") == "UNAUTHORIZED" else 200
        return jsonify(result, status_code)

    sample = _load_sample()
    denied = _check_token(sample, token)
    if denied is not None:
        return jsonify(denied, 403)

    target_run = str(run_id or sample.get("run_id") or "")
    entities = sample.get("entities") or {}
    groups = sample.get("groups") or {}
    units = sample.get("units") or {}

    if not entity_id and not group_id:
        return jsonify({
            "ok": False,
            "code": "UNKNOWN_ENTITY",
            "run_id": target_run,
            "data": None,
            "message": "entity_id 与 group_id 不能同时为空",
        }, 400)

    def _resolve_entity(eid: str, ver: str) -> dict[str, Any] | None:
        entry = entities.get(eid)
        if not isinstance(entry, dict):
            return None
        versions = entry.get("versions") or {}
        if ver == "latest":
            ok_keys = [k for k, v in versions.items() if (v or {}).get("frame_status") != "MISSING_FRAME"]
            chosen_key = ok_keys[-1] if ok_keys else (next(iter(versions)) if versions else "")
        else:
            chosen_key = ver
        snap = versions.get(chosen_key)
        if not isinstance(snap, dict):
            return None
        return {
            "entity_id": entry.get("entity_id", eid),
            "platform": entry.get("platform", ""),
            "group_id": entry.get("group_id", ""),
            "role": entry.get("role", ""),
            **snap,
        }

    if entity_id:
        resolved = _resolve_entity(entity_id, version)
        if resolved is None:
            return jsonify({
                "ok": False,
                "code": "UNKNOWN_ENTITY",
                "run_id": target_run,
                "version": version,
                "data": None,
                "message": f"未找到实体 {entity_id}（版本 {version}）",
            })
        return jsonify({
            "ok": True,
            "code": "OK",
            "run_id": target_run,
            "version": resolved.get("version", version),
            "sim_time_s": resolved.get("sim_time_s"),
            "units": units,
            "data": resolved,
            "source_ref": resolved.get("source_ref"),
        })

    if group_id not in groups:
        return jsonify({
            "ok": False,
            "code": "UNKNOWN_ENTITY",
            "run_id": target_run,
            "version": version,
            "data": None,
            "message": f"未找到分组 {group_id}",
        })

    member_ids = groups.get(group_id) or []
    items = [item for eid in member_ids if (item := _resolve_entity(eid, version)) is not None]
    if not items:
        return jsonify({
            "ok": True,
            "code": "EMPTY_RESULT",
            "run_id": target_run,
            "version": version,
            "units": units,
            "data": [],
            "message": f"分组 {group_id} 在版本 {version} 下暂无记录",
        })
    return jsonify({
        "ok": True,
        "code": "OK",
        "run_id": target_run,
        "version": items[0].get("version", version),
        "sim_time_s": items[0].get("sim_time_s"),
        "units": units,
        "data": items,
        "source_ref": items[0].get("source_ref"),
    })


@router.get(
    "/api/a03/receipt",
    tags=["A03 / A04 综合显控与查询"],
    summary="按请求号查询外部智能体与指令回执",
)
def api_a03_receipt(
    run_id: str = "",
    request_id: str = "",
    include_heartbeat: bool = False,
    token: str = "",
    delay_ms: int = 0,
    simulate_timeout: bool = False,
):
    """按 run_id 与 request_id 查询指令受理/生效/拒收/超时回执及原始记录行号（默认过滤心跳）；delay_ms 与 simulate_timeout 专用于 A03 逆序与超时验收自测。"""
    if delay_ms > 0:
        time.sleep(min(int(delay_ms), 2000) / 1000.0)

    rid = str(request_id or "").strip()

    if _a04_mode():
        target_run = str(run_id or "").strip()
        if not target_run and _a04_mode() == "a04_raw_root":
            target_run, _ = _discover_latest_raw_run(os.getenv("AEROWEAVER_A04_RAW_ROOT", ""))
        if simulate_timeout:
            return jsonify({
                "ok": False,
                "code": "TIMEOUT",
                "run_id": target_run,
                "request_id": rid or "req-timeout-injected",
                "status": "TIMEOUT",
                "effective_sim_time_s": None,
                "reason": "simulated_query_timeout",
                "history": [],
                "source_ref": None,
                "message": "查询超时：未在规定时间内收到上游回执",
            })
        result = a04_query_service.query_request_receipt(
            target_run,
            rid,
            include_heartbeat=include_heartbeat,
            token=token,
        )
        status_code = 403 if result.get("code") == "UNAUTHORIZED" else 200
        return jsonify(result, status_code)

    sample = _load_sample()
    denied = _check_token(sample, token)
    if denied is not None:
        return jsonify(denied, 403)

    target_run = str(run_id or sample.get("run_id") or "")

    if simulate_timeout:
        return jsonify({
            "ok": False,
            "code": "TIMEOUT",
            "run_id": target_run,
            "request_id": rid or "req-timeout-injected",
            "status": "TIMEOUT",
            "effective_sim_time_s": None,
            "reason": "simulated_query_timeout",
            "history": [],
            "source_ref": None,
            "message": "查询超时：未在规定时间内收到上游回执",
        })

    receipts = sample.get("receipts") or {}
    rec = receipts.get(rid)
    if not isinstance(rec, dict):
        return jsonify({
            "ok": False,
            "code": "UNKNOWN_ENTITY",
            "run_id": target_run,
            "request_id": rid,
            "data": None,
            "message": f"未找到请求回执 {rid}",
        })

    raw_history = list(rec.get("history") or [])
    history = (
        raw_history
        if include_heartbeat
        else [item for item in raw_history if str(item.get("status") or "") != "LEASE_RENEWED"]
    )
    return jsonify({
        "ok": True,
        "code": "OK",
        "run_id": rec.get("run_id", target_run),
        "request_id": rec.get("request_id", rid),
        "entity_id": rec.get("entity_id", ""),
        "action": rec.get("action", ""),
        "status": rec.get("status", ""),
        "effective_sim_time_s": rec.get("effective_sim_time_s"),
        "reason": rec.get("reason", ""),
        "history": history,
        "source_ref": rec.get("source_ref"),
    })
