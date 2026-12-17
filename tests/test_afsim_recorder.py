import csv
import json
import math
import tempfile
import unittest
from pathlib import Path

from adapters.afsim_recorder import AfsimRecorder


def _frame():
    return {
        "schema": "aei.afsim.kinematics.v1",
        "seq": 17,
        "sim_time_s": 12.5,
        "sim_rate": 2.0,
        "entities": [
            {
                "platform_index": 1,
                "flight_id": 11,
                "name": "UAV_1",
                "side": "blue",
                "lat_rad": math.radians(24.0),
                "lon_rad": math.radians(121.0),
                "alt_m": 8000.0,
                "heading_rad": math.radians(90.0),
                "pitch_rad": math.radians(2.0),
                "roll_rad": math.radians(-3.0),
                "velocity_ned_mps": [3.0, 4.0, 0.0],
            },
            {
                "platform_index": 2,
                "flight_id": 22,
                "name": "R_S01",
                "side": "red",
                "lat_rad": math.radians(24.1),
                "lon_rad": math.radians(121.1),
                "alt_m": 20.0,
                "heading_rad": 0.0,
                "pitch_rad": 0.0,
                "roll_rad": 0.0,
                "velocity_ned_mps": [0.0, 0.0, 0.0],
            },
        ],
        "control_results": [
            {
                "schema": "aei.afsim.control_result.v1",
                "command_id": "cmd-1",
                "result": "ACCEPTED",
            }
        ],
    }


class AfsimRecorderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_recorder_writes_flat_csv_raw_events_and_manifest(self):
        recorder = AfsimRecorder(
            self.root,
            enabled=True,
            source={"host": "127.0.0.1", "state_port": 19101, "command_port": 19102},
        )
        self.assertTrue(recorder.start())
        self.assertTrue(recorder.active)

        recorder.enqueue(_frame())
        recorder.enqueue({
            "schema": "aei.afsim.weapon_event.v1",
            "sim_time_s": 13.0,
            "event_type": "KILLED",
            "firing_platform_name": "UAV_7",
            "target_platform_name": "R_S01",
            "result": "target destroyed",
        })
        recorder.enqueue({
            "schema": "aei.afsim.radar.v2",
            "sim_time_s": 12.6,
            "radar_tracks": [],
        })
        recorder.close()
        recorder.close()  # idempotent

        run_dirs = list(self.root.iterdir())
        self.assertEqual(len(run_dirs), 1)
        run_dir = run_dirs[0]
        self.assertFalse(recorder.active)
        self.assertEqual(recorder.run_dir, str(run_dir))

        with (run_dir / "telemetry.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 2)
        uav = rows[0]
        self.assertEqual(uav["platform_name"], "UAV_1")
        self.assertEqual(uav["frame_seq"], "17")
        self.assertEqual(float(uav["sim_time_s"]), 12.5)
        self.assertAlmostEqual(float(uav["lat_deg"]), 24.0)
        self.assertAlmostEqual(float(uav["lon_deg"]), 121.0)
        self.assertEqual(float(uav["heading_deg"]), 90.0)
        self.assertEqual(float(uav["pitch_deg"]), 2.0)
        self.assertAlmostEqual(float(uav["roll_deg"]), -3.0)
        self.assertEqual(float(uav["speed_mps"]), 5.0)
        self.assertTrue(uav["received_wall_utc"].endswith("Z"))
        self.assertEqual(rows[1]["platform_name"], "R_S01")
        self.assertEqual(uav["run_id"], rows[1]["run_id"])

        with (run_dir / "events.jsonl").open(encoding="utf-8") as handle:
            events = [json.loads(line) for line in handle]
        self.assertEqual(len(events), 3)
        self.assertEqual([event["event_seq"] for event in events], [1, 2, 3])
        embedded, weapon, radar = events
        self.assertEqual(embedded["schema"], "embedded_control_result")
        self.assertEqual(embedded["payload"]["command_id"], "cmd-1")
        self.assertEqual(weapon["schema"], "aei.afsim.weapon_event.v1")
        self.assertEqual(weapon["payload"]["target_platform_name"], "R_S01")
        self.assertEqual(radar["schema"], "aei.afsim.radar.v2")

        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], "aeroweaver.afsim_recording.manifest.v1")
        self.assertEqual(manifest["status"], "closed")
        self.assertTrue(manifest["files"]["files_closed"])
        self.assertEqual(manifest["messages_received"], 3)
        self.assertEqual(manifest["telemetry_frames"], 1)
        self.assertEqual(manifest["telemetry_rows"], 2)
        self.assertEqual(manifest["event_records"], 3)
        self.assertEqual(manifest["embedded_control_results"], 1)
        self.assertEqual(manifest["embedded_control_results_seen"], 1)
        self.assertEqual(manifest["dedup_dropped_rows"], 0)
        self.assertEqual(manifest["unique_control_results"], 1)
        self.assertEqual(manifest["dropped_messages"], 0)
        self.assertEqual(manifest["write_errors"], 0)
        self.assertEqual(manifest["finalization_errors"], 0)
        self.assertEqual(manifest["platforms"], {"R_S01": 1, "UAV_1": 1})
        self.assertEqual(manifest["weapon_event_types"], {"KILLED": 1})
        self.assertEqual(manifest["source"]["state_port"], 19101)
        self.assertEqual(manifest["first_sim_time_s"], 12.5)
        self.assertEqual(manifest["last_sim_time_s"], 12.6)

    def test_disabled_recorder_creates_nothing(self):
        recorder = AfsimRecorder(self.root / "disabled", enabled=False)
        self.assertFalse(recorder.start())
        recorder.enqueue(_frame())
        recorder.close()
        self.assertFalse((self.root / "disabled").exists())

    def test_repeated_embedded_control_result_is_written_once(self):
        recorder = AfsimRecorder(self.root, enabled=True)
        self.assertTrue(recorder.start())
        result = {
            "seq": 0, "status": "RECEIVED", "command_id": "cmd-1",
            "mode": "WAYPOINT", "reason": "command_received_by_plugin",
            "sim_time_s": 1.0,
        }
        for seq in (17, 18):
            frame = _frame()
            frame["seq"] = seq
            frame["control_results"] = [dict(result)]
            recorder.enqueue(frame)
        recorder.close()

        run_dir = next(self.root.iterdir())
        with (run_dir / "events.jsonl").open(encoding="utf-8") as handle:
            events = [json.loads(line) for line in handle]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["schema"], "embedded_control_result")
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["embedded_control_results"], 1)
        self.assertEqual(manifest["embedded_control_results_seen"], 2)
        self.assertEqual(manifest["dedup_dropped_rows"], 1)
        self.assertEqual(manifest["unique_control_results"], 1)

    def test_standalone_and_embedded_control_result_share_seen_set(self):
        recorder = AfsimRecorder(self.root, enabled=True)
        self.assertTrue(recorder.start())
        result = {
            "seq": 0, "status": "RECEIVED", "command_id": "cmd-1",
            "mode": "WAYPOINT", "reason": "command_received_by_plugin",
            "sim_time_s": 1.0,
        }
        recorder.enqueue({"schema": "aei.afsim.control_result.v1", **result})
        frame = _frame()
        frame["control_results"] = [dict(result)]
        recorder.enqueue(frame)
        recorder.close()

        run_dir = next(self.root.iterdir())
        with (run_dir / "events.jsonl").open(encoding="utf-8") as handle:
            events = [json.loads(line) for line in handle]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["schema"], "aei.afsim.control_result.v1")
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["embedded_control_results"], 0)
        self.assertEqual(manifest["embedded_control_results_seen"], 1)
        self.assertEqual(manifest["dedup_dropped_rows"], 1)
        self.assertEqual(manifest["unique_control_results"], 1)

    def test_distinct_control_results_are_kept(self):
        recorder = AfsimRecorder(self.root, enabled=True)
        self.assertTrue(recorder.start())
        frame = _frame()
        frame["control_results"] = [
            {"seq": 0, "status": "RECEIVED", "command_id": "cmd-1"},
            {"seq": 1, "status": "APPLIED", "command_id": "cmd-1"},
        ]
        recorder.enqueue(frame)
        recorder.close()

        run_dir = next(self.root.iterdir())
        with (run_dir / "events.jsonl").open(encoding="utf-8") as handle:
            events = [json.loads(line) for line in handle]
        self.assertEqual(len(events), 2)
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["embedded_control_results"], 2)
        self.assertEqual(manifest["embedded_control_results_seen"], 2)
        self.assertEqual(manifest["dedup_dropped_rows"], 0)
        self.assertEqual(manifest["unique_control_results"], 2)

    def test_malformed_event_does_not_escape_callback_or_stop_later_writes(self):
        recorder = AfsimRecorder(self.root, enabled=True)
        recorder.start()
        recorder.enqueue({
            "schema": "aei.afsim.weapon_event.v1",
            "event_type": "DAMAGED",
            "target_damage_factor": float("nan"),
        })
        recorder.enqueue({
            "schema": "aei.afsim.weapon_event.v1",
            "event_type": "FIRED",
            "firing_platform_name": "UAV_7",
        })
        recorder.close()

        run_dir = next(self.root.iterdir())
        with (run_dir / "events.jsonl").open(encoding="utf-8") as handle:
            events = [json.loads(line) for line in handle]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["event_type"], "FIRED")
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["write_errors"], 1)
        self.assertEqual(manifest["event_records"], 1)
        self.assertEqual(manifest["status"], "closed")


if __name__ == "__main__":
    unittest.main()
