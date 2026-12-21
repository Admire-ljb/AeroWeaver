"""SeadMission keeps the first-selection source separate from later dynamic plans."""

from sead.mission import SeadMission


def test_initial_plan_source_survives_dynamic_claim():
    mission = SeadMission()
    mission.reset("mission-test")
    mission.set_plan_source("UAV_2", "llm", initial=True)
    mission.set_plan_source("UAV_2", "dynamic_claim")

    summary = mission.summary()
    assert summary["initial_plan_source"]["UAV_2"] == "llm"
    assert summary["plan_source"]["UAV_2"] == "dynamic_claim"


def test_initial_plan_source_is_not_overwritten():
    mission = SeadMission()
    mission.reset("mission-test")
    mission.set_plan_source("UAV_2", "llm", initial=True)
    mission.set_plan_source("UAV_2", "llm_invalid_fallback", initial=True)

    assert mission.summary()["initial_plan_source"]["UAV_2"] == "llm"


def test_commander_render_and_replan_llm_outcomes_are_summarized():
    mission = SeadMission()
    mission.reset("mission-test")
    mission.commander_render_source = "llm"
    mission.record_replan_llm("UAV_2", ok=True)
    mission.record_replan_llm("UAV_2", ok=False)

    summary = mission.summary()
    assert summary["commander_render_source"] == "llm"
    assert summary["replan_llm_results"]["UAV_2"] == ["llm_ok", "llm_failed"]
