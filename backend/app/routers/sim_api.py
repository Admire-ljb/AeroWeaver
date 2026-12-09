"""MPE 实验环境路由（server.py L6472-6494 平移）。

mock 任务路由由 sim/mock_task_api 以 APIRouter 形式挂载（步骤 5 改造后
从 main.py include）。
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.routers.common import jsonify

router = APIRouter()


class MpeProbeRequest(BaseModel):
    seed: int = 0


@router.get("/api/environments/mpe")
def api_mpe_environments():
    """List the official MPE2 catalog and semantic role templates."""
    from memory.roles import role_catalog
    from sim.mpe_catalog import list_mpe2_environments
    return jsonify({
        "ok": True,
        "source": "Farama MPE2",
        "environments": list_mpe2_environments(),
        "roles": role_catalog(),
    })


@router.post("/api/environments/mpe/{scenario_id}/probe")
def api_mpe_probe(scenario_id: str, payload: MpeProbeRequest = MpeProbeRequest()):
    """Reset and close one MPE2 environment to verify local availability."""
    from sim.mpe_catalog import probe_mpe2_environment
    data = payload.model_dump()
    try:
        result = probe_mpe2_environment(scenario_id, seed=int(data.get("seed", 0)))
    except Exception as exc:
        return jsonify({"ok": False, "scenario_id": scenario_id, "error": str(exc)}, 503)
    return jsonify({"ok": True, **result})
