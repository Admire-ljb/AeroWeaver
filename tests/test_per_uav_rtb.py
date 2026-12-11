"""单机返航退出当前作战关系：账本、执行门与态势投影必须一致。"""
from types import SimpleNamespace
from unittest.mock import Mock

from py_trees.common import Status

from sead import behavior_tree as bt
from sead.mission import SeadMission
from sead.runtime import _engagements_snapshot


def _mission_with_ar_claim():
    mission = SeadMission()
    mission.reset("test-single-rtb")
    mission.seed_preplan({"UAV_3": "R_S02", "UAV_2": "R_S01", "UAV_7": "R_C01"})
    mission.pair_follow_target("UAV_6")
    return mission


def test_recalling_ar_releases_all_current_engagement_bookkeeping():
    mission = _mission_with_ar_claim()
    assert mission.arm_target("UAV_3") == "R_S02"
    assert mission.recall("UAV_3") is True
    assert mission.is_recalled("UAV_3")
    assert "R_S02" not in mission.claims
    assert mission.arm_target("UAV_3") == ""
    assert mission.seed_target("UAV_3") is None
    assert "UAV_3" not in mission.summary()["preplan"]
    assert mission.summary()["recalled"] == ["UAV_3"]
    # 其他飞机的认领和作战关系不受影响。
    assert mission.claims["R_S01"] == "UAV_2"
    assert mission.preferred["UAV_7"] == "R_C01"
    assert any("UAV_3" in event["text"] and "R_S02" in event["text"]
               and "返航" in event["text"] for event in mission.events_tail(10))


def test_recalled_aircraft_cannot_reclaim_or_follow_and_target_can_be_taken_over():
    mission = _mission_with_ar_claim()
    mission.recall("UAV_3")
    assert mission.claimable("UAV_3") is None
    assert mission.claim_next("UAV_3") is None
    assert mission.pair_follow_target("UAV_3") is None
    assert mission.claim("R_S02", "UAV_3") is False
    # 原 UAV_3 目标已经空出，其他存活反辐射机可确定性接棒，无需 LLM。
    assert mission.claim_next("UAV_4") == "R_S02"
    # 重复返航只回执，不重复生成退出事件。
    assert mission.recall("UAV_3") is False
    assert sum("指挥官单机返航指令" in event["text"] for event in mission.events_tail(20)) == 1


def test_recalled_strike_aircraft_has_no_engagement_line_but_bda_is_retained():
    mission = SeadMission()
    mission.reset("test-single-rtb")
    mission.seed_preplan({"UAV_3": "R_S02", "UAV_7": "R_C01"})
    mission.record_shot("R_C01", "UAV_7", 100.0)
    mission.recall("UAV_3")
    mission.recall("UAV_7")
    adapter = SimpleNamespace(
        mission=mission,
        alive=lambda robot_id: True,
        world=lambda: SimpleNamespace(sim_time_s=120.0),
    )
    entries = _engagements_snapshot(adapter)
    assert not any(entry["robot"] == "UAV_3" for entry in entries)
    assert not any(entry["phase"] in {"claimed", "paired", "striking", "impacting"}
                   and entry["robot"] == "UAV_7" for entry in entries)
    # 已发射弹药仍在 BDA 窗口：只留待评估记录，不画该机继续参战的连线。
    assert entries == [{"robot": "UAV_7", "target": "R_C01", "role": "striker",
                        "phase": "weapon_inflight"}]
    adapter.world = lambda: SimpleNamespace(sim_time_s=260.0)
    assert _engagements_snapshot(adapter) == []


def _ctx(mission, robot_id, skill):
    return bt.SeadContext(SimpleNamespace(
        mission=mission,
        position_of=lambda rid: {"lat_deg": 24.2, "lon_deg": 121.0, "alt_m": 7000.0},
        alive=lambda rid: True,
        unresponsive=lambda rid: False,
        route_error=lambda rid: "",
        world=lambda: SimpleNamespace(sim_time_s=100.0),
        fly_to=Mock(return_value={"status": "ACCEPTED"}),
        fly_to_marked=Mock(return_value={"status": "ACCEPTED"}),
        call_script=Mock(return_value={"status": "OK"}),
        say=Mock(),
    ), robot_id, skill)


def test_recall_stops_approach_before_any_new_attack_route():
    mission = _mission_with_ar_claim()
    mission.mark_observed("R_S02", 24.3, 121.6, 100.0)
    mission.recall("UAV_3")
    ctx = _ctx(mission, "UAV_3", "sead_decoy_strike")
    node = bt.FlyToMarked(ctx, "R_S02")
    node.initialise()
    assert node.update() == Status.FAILURE
    ctx.adapter.fly_to.assert_not_called()
    ctx.adapter.fly_to_marked.assert_not_called()
    assert "返航" in ctx.message


def test_recall_blocks_fire_and_impact_even_if_already_at_terminal_gate():
    mission = _mission_with_ar_claim()
    mission.mark_observed("R_S02", 24.3, 121.6, 100.0)
    mission.grant_clearance("清场")
    mission.recall("UAV_3")
    ctx = _ctx(mission, "UAV_3", "sead_decoy_strike")
    node = bt.Impact(ctx, "R_S02")
    node.initialise()
    assert node.update() == Status.FAILURE
    ctx.adapter.call_script.assert_not_called()

    mission.claim("R_C01", "UAV_7")
    mission.recall("UAV_7")
    ctx = _ctx(mission, "UAV_7", "sead_strike")
    node = bt.Fire(ctx, "R_C01")
    node.initialise()
    assert node.update() == Status.FAILURE
    ctx.adapter.call_script.assert_not_called()
