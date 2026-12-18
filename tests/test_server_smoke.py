import threading
from types import SimpleNamespace

from fastapi.testclient import TestClient


def _main():
    import app.main as main

    return main


def test_app_imports_and_exposes_fastapi_and_socketio():
    main = _main()
    from app.sio import sio

    assert main.fast_app is not None
    assert main.asgi_app is not None
    assert sio is not None


def test_status_endpoint_responds_with_system_state():
    main = _main()
    client = TestClient(main.fast_app)
    response = client.get("/api/status")
    assert response.status_code == 200
    payload = response.json()
    assert "initialized" in payload
    assert "mode" in payload


def test_root_route_is_not_served_by_api_backend():
    """5001 is a pure API backend; the UI lives on the vite preview server."""
    main = _main()
    assert TestClient(main.fast_app).get("/").status_code == 404


def test_skill_inventory_query_uses_live_registry(monkeypatch):
    main = _main()
    from app.state import state
    from app.services import catalog as catalog_module

    monkeypatch.setattr(state, "current_robot", "UAV_1")
    monkeypatch.setattr(catalog_module, "_get_skill_catalog", lambda robot_id=None: {
        "UAV_1": [{"name": "takeoff"}, {"name": "land"}, {"name": "hover"}],
        "UAV_2": [{"name": "takeoff"}, {"name": "land"}, {"name": "hover"}],
    })

    reply = catalog_module._build_skill_inventory_reply("现在有多少注册的技能")

    assert "UAV_1 注册了 3 个" in reply
    assert "2 架已注册无人机" in reply
    assert "去重为 3 个" in reply
    assert "实例总数为 6 个" in reply


def test_non_inventory_message_is_not_intercepted():
    from app.services.catalog import _build_skill_inventory_reply

    assert _build_skill_inventory_reply("让 UAV_1 起飞") is None


def test_mock_registry_hides_sensor_dependent_skills(monkeypatch):
    from app.services.registries import (
        _MOCK_HIDDEN_SENSOR_SKILLS,
        _build_robot_registry,
    )

    monkeypatch.setenv("SIM_ADAPTER", "mock")

    registry, count = _build_robot_registry("UAV_1", "UAV")
    catalog_names = {entry["name"] for entry in registry.get_skill_catalog()}

    assert registry.adapter_profile == "mock"
    assert count == len(registry)
    assert {
        "takeoff", "land", "fly_to", "fly_relative", "hover",
        "get_position", "get_battery", "look_around", "report",
    } <= catalog_names
    assert _MOCK_HIDDEN_SENSOR_SKILLS.isdisjoint(catalog_names)
    assert "area_recon" not in catalog_names
    assert registry.allows_soft_skill("area_recon") is False


def test_mock_profile_hides_document_skill_api(monkeypatch):
    from app.state import state
    from app.services.registries import _build_robot_registry

    monkeypatch.setenv("SIM_ADAPTER", "mock")
    registry, _ = _build_robot_registry("UAV_1", "UAV")
    monkeypatch.setattr(state, "robot_registries", {"UAV_1": registry})
    client = TestClient(_main().fast_app)

    listing = client.get("/api/skills/soft")
    creation = client.post(
        "/api/skills/soft",
        json={"name": "mock_hidden_strategy", "content": "# hidden"},
    )

    assert listing.status_code == 200
    assert listing.json()["count"] == 0
    assert listing.json()["skills"] == []
    assert creation.status_code == 409
    assert creation.json()["adapter_profile"] == "mock"


def test_global_motion_stop_brakes_every_assigned_uav(monkeypatch):
    from app.services import task_runner

    calls = []

    class FakeAdapter:
        def request_stop(self):
            calls.append(("interrupt", None))

        def stop_velocity_for(self, robot_id):
            calls.append(("brake", robot_id))
            return SimpleNamespace(success=True)

    adapter = FakeAdapter()
    monkeypatch.setattr("adapters.adapter_manager.get_all_adapters", lambda: [adapter])
    monkeypatch.setattr("adapters.adapter_manager.get_primary_adapter", lambda: adapter)

    stopped = task_runner._stop_all_adapter_motion(["UAV_1", "UAV_2", "UAV_3"])

    assert calls.count(("interrupt", None)) == 1
    assert [(kind, robot) for kind, robot in calls if kind == "brake"] == [
        ("brake", "UAV_1"),
        ("brake", "UAV_2"),
        ("brake", "UAV_3"),
    ]
    assert stopped == ["UAV_1", "UAV_2", "UAV_3"]


def test_global_stop_cancels_mission_agents_and_communication(monkeypatch):
    from app.state import state
    from app.services import task_runner
    from brain.mission_progress import MissionProgressTracker
    from brain.uav_agent_context import UAVAgentContextStore

    tracker = MissionProgressTracker()
    tracker.start(
        "mission-stop",
        "Search the task area",
        "Split the area",
        [
            {"robot_id": "UAV_1", "task": "west"},
            {"robot_id": "UAV_2", "task": "east"},
        ],
        [],
        10,
    )
    contexts = UAVAgentContextStore()
    contexts.establish_links(["UAV_1", "UAV_2"], "mission-stop")
    stop_event = threading.Event()

    monkeypatch.setattr(state, "mission_progress", tracker)
    monkeypatch.setattr(state, "agent_contexts", contexts)
    monkeypatch.setattr(state, "_ai_stop_event", stop_event)
    monkeypatch.setattr(state, "is_executing", False)
    monkeypatch.setattr(state, "_current_agent_loop", None)
    monkeypatch.setattr(state, "executing_robot_snapshot", lambda: ["UAV_1", "UAV_2"])
    monkeypatch.setattr(state, "get_world_snapshot", lambda: {"robots": {}})
    monkeypatch.setattr(state, "push_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(task_runner, "_stop_all_adapter_motion", lambda robot_ids: list(robot_ids))
    monkeypatch.setattr(task_runner, "_emit_commander_progress", lambda sid: tracker.snapshot())
    monkeypatch.setattr(task_runner, "emit", lambda *args, **kwargs: None)

    result = task_runner._stop_current_task()
    mission = tracker.snapshot()
    context_snapshot = contexts.snapshot()

    assert result["stopped"] is True
    assert result["status"] == "cancelled"
    assert result["robot_ids"] == ["UAV_1", "UAV_2"]
    assert stop_event.is_set()
    assert mission["status"] == "cancelled"
    assert all(agent["status"] == "cancelled" for agent in mission["agents"])
    assert context_snapshot["contexts"]["UAV_1"]["status"] == "cancelled"
    assert not any(link["status"] == "active" for link in context_snapshot["links"])


def test_real_adapter_registry_keeps_perception_and_document_skills(monkeypatch):
    from app.services.registries import _build_robot_registry

    monkeypatch.setenv("SIM_ADAPTER", "airsim")

    registry, _ = _build_robot_registry("UAV_1", "UAV")
    catalog_names = {entry["name"] for entry in registry.get_skill_catalog()}

    assert registry.adapter_profile == "default"
    assert {"observe", "perceive", "detect_object", "get_sensor_data"} <= catalog_names
    assert "area_recon" in catalog_names
    assert registry.allows_soft_skill("area_recon") is True


def test_adapter_disconnect_endpoint_closes_adapters_gracefully(monkeypatch):
    main = _main()
    from adapters import adapter_manager

    calls = []

    class FakeAdapter:
        name = "fake-afsim"

        def disconnect(self):
            calls.append(self.name)

    monkeypatch.setattr(adapter_manager, "get_all_adapters", lambda: [FakeAdapter()])

    response = TestClient(main.fast_app).post("/api/adapter/disconnect")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "disconnected": 1, "errors": []}
    assert calls == ["fake-afsim"]
