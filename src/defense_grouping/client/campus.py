"""Offline XJTU venue and period references. No availability is inferred here."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from importlib.resources import files


@dataclass(frozen=True)
class Venue:
    campus: str
    building: str
    designation: str
    capacity: int

    @property
    def name(self) -> str:
        return self.designation.removeprefix(f"{self.building}-")


@dataclass(frozen=True)
class CampusReference:
    date: str
    buildings: dict[str, list[str]]
    venues: tuple[Venue, ...]
    schedules: dict[str, dict[str, dict[str, str]]]

    def rooms(self, campus: str, building: str) -> list[Venue]:
        return [r for r in self.venues if r.campus == campus and r.building == building]


@cache
def reference() -> CampusReference:
    root = files("defense_grouping.client")
    campus = json.loads(root.joinpath("xjtu_reference.json").read_text(encoding="utf-8"))
    catalogue = json.loads(root.joinpath("xjtu_rooms.json").read_text(encoding="utf-8"))
    venues = tuple(Venue(*row) for row in catalogue["rooms"])
    buildings = campus["buildings"]
    for room in venues:
        names = buildings.setdefault(room.campus, [])
        if room.building not in names:
            names.append(room.building)
    return CampusReference(catalogue["date"], buildings, venues, campus["schedules"])
