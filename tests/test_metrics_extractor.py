# -*- coding: utf-8 -*-
"""metrics_extractor 的最小回归：表头中文、六列、关键指标可复算、缺文件快速失败。"""
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "experiments"))
import metrics_extractor as mx


def _write_fixture(
    root: Path,
    *,
    clearance_ready_wall: float = 301.0,
    clearance_request_wall: float = 302.0,
    clearance_wall: float = 310.0,
) -> Path:
    raw = root / "raw"
    raw.mkdir(parents=True)
    meta = {
        "type": "meta",
        "mission_id": "mission-test",
        "mission_issued_wall": 100.0,
        "pending_ready_wall": 110.5,
        "mission_started_wall": 111.0,
        "anchors_source": {"mission_issued_wall": "backend"},
        "recording_dir": "",
        "sim_rate": 4.0,
        "poll_s": 2.0,
        "pending_plan": {"target_plan": {"UAV_2": "R_S01", "UAV_3": "R_S02"}},
    }
    snapshot = {
        "wall": 111.0, "wall_utc": "2026-12-11T05:14:09.637Z", "mono_s": 1.0,
        "sim_time_s": 272.2, "sim_rate": 4.0, "phase": "executing",
        "radar_clear": 0, "alive_nodes": ["R_S01"], "destroyed_nodes": [],
        "pending_plan_ready": 0, "events_total": 0,
        "summary": {
            "plan_source": {
                **{robot: "llm" for robot in mx.ROBOTS},
                "UAV_2": "dynamic_claim",
                "UAV_6": "llm_invalid_fallback",
                "UAV_7": "mopup",
            },
            "initial_plan_source": {
                **{robot: "llm" for robot in mx.ROBOTS},
                "UAV_6": "llm_invalid_fallback",
            },
            "commander_source": "llm",
            "commander_render_source": "llm",
            "replan_llm_results": {
                "UAV_3": ["llm_ok"],
                "UAV_2": ["llm_failed", "llm_ok"],
            },
            # 模拟 RTB 之后黑板 seeded/seed_fallbacks 已被清空；预案统计必须仍能从事件恢复。
            "preplan": {},
            "preplan_fallback": {},
            "node_destroyed_by": {"R_S01": "UAV_2"},
            "marked_nodes": {},
        },
    }
    events = [
        {"kind": "plan", "action": "seed_applied", "node": "R_S01", "robot": "UAV_2",
         "wall": 112.0, "sim_time_s": 280.0},
        {"kind": "plan", "action": "seed_applied", "node": "R_S02", "robot": "UAV_3",
         "wall": 113.0, "sim_time_s": 281.0},
        {"kind": "plan", "action": "seed_fallback", "node": "R_S02", "robot": "UAV_3",
         "wall": 114.0, "sim_time_s": 282.0, "reason": "seed_target_destroyed"},
        {"kind": "sensor", "action": "isr_mark", "node": "R_S01", "wall": 150.0, "sim_time_s": 400.0},
        {"kind": "engagement", "action": "claim", "node": "R_F01", "robot": "UAV_4", "wall": 140.0, "sim_time_s": 380.0},
        {"kind": "engagement", "action": "claim", "node": "R_S01", "robot": "UAV_8", "wall": 145.0, "sim_time_s": 385.0},
        {"kind": "engagement", "action": "impact", "node": "R_F01", "robot": "UAV_4", "wall": 160.0, "sim_time_s": 420.0},
        {"kind": "engagement", "action": "shot", "node": "R_S01", "robot": "UAV_8", "wall": 265.0, "sim_time_s": 860.0},
        {"kind": "bda", "action": "destroy", "node": "R_S01", "robot": "UAV_8", "wall": 200.0, "sim_time_s": 700.0},
        {"kind": "bda", "action": "destroy", "node": "R_S02", "robot": "UAV_3", "wall": 250.0, "sim_time_s": 800.0},
        {"kind": "bda", "action": "destroy", "node": "R_F01", "robot": "UAV_4", "wall": 280.0, "sim_time_s": 900.0},
        {"kind": "bda", "action": "destroy", "node": "R_G01", "robot": "UAV_7", "wall": 300.0, "sim_time_s": 950.0},
        {"kind": "bda", "action": "destroy", "node": "R_C01", "robot": "UAV_7", "wall": 301.0, "sim_time_s": 952.0},
        {"kind": "request", "action": "clearance_ready", "robot": "UAV_8",
         "wall": clearance_ready_wall, "sim_time_s": 954.0},
        # 另一架更早就绪：全局口径应取全体最早，而不是请求者 UAV_8 自己的就绪时间。
        {"kind": "request", "action": "clearance_ready", "robot": "UAV_7",
         "wall": clearance_ready_wall - 0.5, "sim_time_s": 953.5},
        {"kind": "request", "action": "clearance_request", "robot": "UAV_8",
         "wall": clearance_request_wall, "sim_time_s": 955.0},
        {"kind": "order", "action": "clearance", "wall": clearance_wall,
         "sim_time_s": 970.0},
        {"kind": "order", "action": "rtb", "wall": 330.0, "sim_time_s": 1020.0},
        {"kind": "replan", "robot": "UAV_3", "wall": 170.0},
    ]
    snapshot["events_new"] = [{**event, "seq": index}
                               for index, event in enumerate(events, 1)]
    with (raw / "mission_state.jsonl").open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(meta, ensure_ascii=False) + "\n")
        handle.write(json.dumps(snapshot, ensure_ascii=False) + "\n")
    return root


def _rows(root: Path) -> list[dict]:
    meta, snapshots, events = mx.load_round(root)
    return mx.build_rows(meta, snapshots, events)


def _values(rows: list[dict], metric: str) -> dict:
    return {row["对象"]: row["数值"] for row in rows if row["指标"] == metric}


def test_headers_are_the_six_chinese_columns(tmp_path):
    root = _write_fixture(tmp_path / "round_01")
    meta, snapshots, events = mx.load_round(root)
    rows = mx.build_rows(meta, snapshots, events)
    assert list(mx.HEADERS) == ["类别", "指标", "对象", "数值", "单位", "数据来源"]
    assert all(set(row) == set(mx.HEADERS) for row in rows)


def test_key_durations_are_wall_clock_differences(tmp_path):
    rows = _rows(_write_fixture(tmp_path / "round_01"))
    assert _values(rows, "参谋分解耗时")["—"] == "10.5"
    assert _values(rows, "确认时延")["—"] == "0.5"
    assert _values(rows, "首个 ISR 标记时刻")["—"] == "50"
    # 确认→首杀 = 200 - 111
    assert _values(rows, "各节点分段耗时")["全程：确认→首杀"] == "89"
    # 雷达清空 = 最后一个雷达 R_G01 的摧毁时刻 300；清场 310
    assert _values(rows, "各节点分段耗时")["全程：首杀→雷达清空"] == "100"
    assert _values(rows, "各节点分段耗时")["全程：雷达清空→清场"] == "10"
    assert _values(rows, "清场响应时延")["就绪→请求"] == "1.5"
    assert _values(rows, "清场响应时延")["请求→下达"] == "8"
    assert _values(rows, "返航时延")["任务终结→返航"] == "29"


def test_clearance_segment_follows_actual_order(tmp_path):
    root = _write_fixture(
        tmp_path / "round_01",
        clearance_ready_wall=248.0,
        clearance_request_wall=249.0,
        clearance_wall=250.0,
    )
    rows = _rows(root)
    segments = _values(rows, "各节点分段耗时")
    assert segments["全程：清场→雷达清空"] == "50"
    assert "全程：雷达清空→清场" not in segments


def test_replan_count_and_win_attribution(tmp_path):
    rows = _rows(_write_fixture(tmp_path / "round_01"))
    replans = _values(rows, "每机重规划次数")
    assert replans["UAV_3"] == "1"
    assert replans["UAV_1"] == "0"
    assert replans["合计"] == "1"
    assert _values(rows, "战果归属")["R_S01"] == "UAV_2"


def test_initial_and_final_plan_sources_are_distinct(tmp_path):
    rows = _rows(_write_fixture(tmp_path / "round_01"))
    initial = _values(rows, "初始分解来源")
    final = _values(rows, "最终计划来源")

    assert initial["UAV_2"] == "大模型"
    assert final["UAV_2"] == "动态认领"
    assert initial["UAV_6"] == "确定性回退"
    assert final["UAV_6"] == "LLM失败回退"
    assert final["UAV_7"] == "清剿认领"


def test_preplan_stats_survive_rtb_clearing(tmp_path):
    rows = _rows(_write_fixture(tmp_path / "round_01"))
    preplan = _values(rows, "预案认领生效与回退")
    assert preplan["预案计划数"] == "2"
    assert preplan["预案生效数"] == "2"
    assert preplan["预案回退数"] == "1"
    assert preplan["预案跳过数"] == "0"
    assert preplan["生效率"] == "100.0%"


def test_commander_render_and_replan_llm_status(tmp_path):
    rows = _rows(_write_fixture(tmp_path / "round_01"))
    assert _values(rows, "参谋命令渲染")["—"] == "大模型成功"
    replan_llm = _values(rows, "重规划LLM结果")
    assert replan_llm["UAV_3"] == "成功 1 / 失败 0"
    assert replan_llm["UAV_2"] == "成功 1 / 失败 1"


def test_claim_change_rows_include_clock_robot_and_kind(tmp_path):
    rows = _rows(_write_fixture(tmp_path / "round_01"))
    claims = [row for row in rows if row["指标"] == "认领簿变动轨迹"]
    assert any(
        row["对象"].startswith("R_F01 @") and row["数值"] == "AR 认领 / UAV_4"
        for row in claims
    )
    assert any(
        row["对象"].startswith("R_S01 @") and row["数值"] == "战斗机认领 / UAV_8"
        for row in claims
    )
    assert any(
        row["对象"].startswith("R_S01 @") and row["数值"] == "预案认领 / UAV_2（AR）"
        for row in claims
    )


def test_write_csv_uses_bom_and_chinese_header(tmp_path):
    root = _write_fixture(tmp_path / "round_01")
    out = tmp_path / "metrics.csv"
    assert mx.main([str(root), "--out", str(out)]) == 0
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    with out.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == list(mx.HEADERS)
        assert any(row["指标"] == "参谋分解耗时" for row in reader)


def test_missing_raw_files_fail_fast(tmp_path):
    assert mx.main([str(tmp_path)]) == 2
