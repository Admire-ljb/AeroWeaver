"""Standoff readiness logs a dedicated clearance_ready event before the request."""

from types import SimpleNamespace

from sead import behavior_tree as bt


class _Mission:
    def __init__(self):
        self.events = []
        self.requests = set()

    def strike_permitted(self):
        return False

    def all_destroyed(self):
        return False

    def should_request(self, key):
        if key in self.requests:
            return False
        self.requests.add(key)
        return True

    def log(self, text, **kwargs):
        self.events.append((text, kwargs))


class _Ctx:
    robot_id = "UAV_7"
    platform = "B_TRK1"

    def __init__(self, mission):
        self.mission = mission

    def sim_time(self):
        return 100.0


def test_hold_for_clearance_logs_ready_event_once(monkeypatch):
    monkeypatch.setattr(bt, "LegCycler", lambda *_args, **_kwargs: SimpleNamespace())
    mission = _Mission()
    node = bt.HoldForClearance(_Ctx(mission), [(24.22, 121.05)])

    node.on_enter()
    node.on_enter()

    ready = [kwargs for _text, kwargs in mission.events
             if kwargs.get("action") == "clearance_ready"]
    assert len(ready) == 1
    assert ready[0]["kind"] == "request"
    assert ready[0]["robot"] == "UAV_7"
    assert ready[0]["sim_time"] == 100.0
