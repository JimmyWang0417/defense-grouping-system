"""Extract locations and normal capacities from an explicit XJTUToolBox room snapshot.

No accounts, network calls, attendance or period-level occupancy are needed.
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Any

DESTINATION = Path(__file__).resolve().parents[1] / "src/defense_grouping/client/xjtu_rooms.json"


def extract_rooms(snapshot: dict[str, Any]) -> list[list[str | int]]:
    records: dict[tuple[str, str, str], int] = {}
    for by_period in snapshot["data"].values():
        # Index 0 contains all venues. Periods 1–11 only describe the source date.
        for row in by_period.get("0", []):
            campus, building, name, kind = (
                str(row.get(key) or "").strip()
                for key in ("campusName", "buildingName", "name", "type")
            )
            capacity = row.get("capacity")
            if (
                not all((campus, building, name, kind))
                or kind in {"体育场地", "测试专用"}
                or type(capacity) is not int
                or not 1 <= capacity <= 10000
            ):
                continue
            key = campus, building, name
            if records.setdefault(key, capacity) != capacity:
                raise ValueError(f"同一教室有不同容量，请核实：{name}")
    if not records:
        raise ValueError("快照中没有有效场地，已保留原目录。")
    return [[*key, value] for key, value in sorted(records.items())]


def main() -> None:
    parser = argparse.ArgumentParser(description="仅提取教室位置与普通座位数")
    parser.add_argument("snapshot", type=Path, help="empty_room_result_YYYY-MM-DD.json")
    parser.add_argument("--output", type=Path, default=DESTINATION)
    args = parser.parse_args()
    as_of = date.fromisoformat(args.snapshot.stem.removeprefix("empty_room_result_"))
    rows = extract_rooms(json.loads(args.snapshot.read_text(encoding="utf-8")))
    payload = {"date": as_of.isoformat(), "rooms": rows}
    args.output.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"已提取 {len(rows)} 间教室，资料日期 {as_of}。")


if __name__ == "__main__":
    main()
