"""Scenario Pack registry and active-scenario resolver."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import threading

from scenarios.base import ScenarioPack, load_scenario_pack

logger = logging.getLogger(__name__)

_SCENARIOS_ROOT = Path(__file__).resolve().parent
_LOCK = threading.RLock()
_PACKS: dict[str, ScenarioPack] = {}


def _discover_packs() -> dict[str, ScenarioPack]:
    packs: dict[str, ScenarioPack] = {}
    for pack_file in sorted(_SCENARIOS_ROOT.glob("*/pack.yaml")):
        try:
            pack = load_scenario_pack(pack_file)
            packs[pack.scenario_id] = pack
        except Exception:
            logger.exception("Failed to load scenario pack: %s", pack_file)
    return packs


def _ensure_loaded() -> dict[str, ScenarioPack]:
    with _LOCK:
        if not _PACKS:
            _PACKS.update(_discover_packs())
        return _PACKS


def reload_scenario_packs() -> dict[str, ScenarioPack]:
    """Reload all YAML scenario packs from disk (useful in tests or hot reload)."""
    with _LOCK:
        _PACKS.clear()
        _PACKS.update(_discover_packs())
        return dict(_PACKS)


def list_scenario_packs() -> dict[str, ScenarioPack]:
    """Return all registered scenario packs keyed by scenario_id."""
    return dict(_ensure_loaded())


def resolve_active_scenario_id(message: str = "", explicit_id: str | None = None) -> str:
    """Resolve active scenario ID from explicit argument, AEROWEAVER_SCENARIO env, or message."""
    packs = _ensure_loaded()
    requested = str(explicit_id or os.getenv("AEROWEAVER_SCENARIO", "dead")).strip().lower()
    if requested and requested != "auto":
        if requested in packs:
            return requested
        logger.warning("Unknown AEROWEAVER_SCENARIO=%r; falling back to 'dead'", requested)

    text = str(message or "").strip().lower()
    if text:
        # Check non-default packs first so explicit "sead"/"压制" beats default "dead".
        for sid, pack in packs.items():
            if sid == "dead":
                continue
            if any(kw in text for kw in pack.keywords):
                return sid
        if "dead" in packs and any(kw in text for kw in packs["dead"].keywords):
            return "dead"

    return "dead" if "dead" in packs else next(iter(packs))


def get_scenario_pack(scenario_id: str | None = None, *, message: str = "") -> ScenarioPack:
    """Return the active ScenarioPack (defaults to 'dead')."""
    packs = _ensure_loaded()
    sid = resolve_active_scenario_id(message=message, explicit_id=scenario_id)
    if sid not in packs:
        raise KeyError(f"Scenario pack {sid!r} not found")
    return packs[sid]
