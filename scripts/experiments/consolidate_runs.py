#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 AFSIM 录制原件并入每轮 raw/，并删除 results/afsim_runs 下的源目录。

batch_runner 在每轮结束时已经复制过一份，但录制器在整批跑完前一直持有文件句柄、
会继续写入，所以**要在仿真/后端停止后再跑一次**，确保 raw/ 里是完整的最新内容。
源目录从批次级 rounds.csv 的 recording_dir 列读取（不再写额外的记录文件）。

用法：
    python scripts/experiments/consolidate_runs.py results/batch_runs/<batch_id>
    python scripts/experiments/consolidate_runs.py results/batch_runs/<batch_id>/round_01
"""
from __future__ import annotations

import argparse
import csv
import shutil
import sys
from pathlib import Path

FILES = ("telemetry.csv", "events.jsonl", "manifest.json")


def _recording_dirs(batch_dir: Path) -> dict[str, str]:
    """rounds.csv: round_dir -> recording_dir"""
    path = batch_dir / "rounds.csv"
    mapping: dict[str, str] = {}
    if not path.is_file():
        return mapping
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            round_dir = str(row.get("round_dir") or "").strip()
            source = str(row.get("recording_dir") or "").strip()
            if round_dir and source:
                mapping[round_dir] = source
    return mapping


def consolidate_round(round_dir: Path, source_text: str) -> str:
    raw_dir = round_dir / "raw"
    source = Path(source_text) if source_text else None
    if source is None or not source.is_dir():
        return f"{round_dir.name}: 源目录不存在（已合并或无录制）"
    copied = 0
    for name in FILES:
        src = source / name
        if src.is_file():
            shutil.copy2(src, raw_dir / name)
            copied += 1
    try:
        shutil.rmtree(source)
        return f"{round_dir.name}: 已复制 {copied} 个文件，源目录已删除"
    except OSError:
        return f"{round_dir.name}: 已复制 {copied} 个文件；源目录被占用（请先停后端）"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="合并 AFSIM 录制原件到 raw/")
    parser.add_argument("directory", help="批次目录，或单个 round 目录")
    args = parser.parse_args(argv)
    target = Path(args.directory)
    if not target.is_dir():
        print(f"目录不存在：{target}", file=sys.stderr)
        return 2
    if target.name.startswith("round_"):
        batch_dir = target.parent
        rounds = [target]
    else:
        batch_dir = target
        rounds = sorted(path for path in target.iterdir()
                        if path.is_dir() and path.name.startswith("round_"))
    if not rounds:
        print(f"没有找到 round_* 目录：{target}", file=sys.stderr)
        return 2
    mapping = _recording_dirs(batch_dir)
    for round_dir in rounds:
        print(consolidate_round(round_dir, mapping.get(round_dir.name, "")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
