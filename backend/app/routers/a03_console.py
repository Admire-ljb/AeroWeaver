"""A03 综合显控与外部智能体接入薄 REST 接口。

先基于离线自测样包（tests/fixtures/a03_console_sample.json）提供四态查询、
缺帧显式标记、回放/容器运行号联动与请求回执查询；待 A04 查询内核
（backend/app/a04_query_service.py）合入后，仅需切换数据源即可无缝复用。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from app.routers.common import jsonify

router = APIRouter()

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_FIXTURE = _REPO_ROOT / "tests" / "fixtures" / "a03_console_sample.json"


def _fixture_path() -> Path:
    override = os.getenv("AEROWEAVER_A03_SAMPLE_PATH", "").strip()
    return Path(override) if override else _DEFAULT_FIXTURE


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


@router.get("/api/a03/manifest")
def api_a03_manifest():
    """Return run metadata, cross-module link templates, and external MCP agent roster."""
    sample = _load_sample()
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
    return jsonify({
        "ok": True,
        "code": "OK",
        "source_mode": "offline_fixture",
        "run_id": sample.get("run_id", ""),
        "scenario_id": sample.get("scenario_id", ""),
        "links": sample.get("links") or {},
        "external_agents": sample.get("external_agents") or [],
        "entities": entities,
        "groups": list((sample.get("groups") or {}).keys()),
        "receipt_ids": list((sample.get("receipts") or {}).keys()),
        "receipt_options": receipt_options,
        "default_token": (sample.get("tokens") or {}).get("authorized", ""),
        "unauthorized_token": (sample.get("tokens") or {}).get("unauthorized", ""),
    })


@router.get("/api/a03/entity-state")
def api_a03_entity_state(
    run_id: str = "",
    entity_id: str | None = None,
    group_id: str | None = None,
    version: str = "latest",
    token: str = "",
):
    """Query one entity or group state (with image, units, source_ref, and explicit missing-frame)."""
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


@router.get("/api/a03/receipt")
def api_a03_receipt(
    run_id: str = "",
    request_id: str = "",
    include_heartbeat: bool = False,
    token: str = "",
    delay_ms: int = 0,
    simulate_timeout: bool = False,
):
    """Query command/request receipt by request_id with optional self-test delay/timeout."""
    sample = _load_sample()
    denied = _check_token(sample, token)
    if denied is not None:
        return jsonify(denied, 403)

    if delay_ms > 0:
        time.sleep(min(int(delay_ms), 2000) / 1000.0)

    target_run = str(run_id or sample.get("run_id") or "")
    rid = str(request_id or "").strip()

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
