"""
Connections between units (docs/AHU_SECTIONS_DESIGN.md, section 5).

Resolved here, in one place, for the host and for anything that builds a set of
units without BACnet (golden traces, tests).  A unit is anything with `.name`,
`.cfg` (its host config entry) and `.model`.

    water   every water connection a model offers (water_connections()) is fed
            from a plant branch: the coil's own `from` / `branch`, else the unit's
            `chw_from` / `chw_branch` or `hw_from` / `hw_branch`
    air     `served_by: <unit>`: VAV boxes in that unit's duct; their zones return to it
            (DOAS links: section 6, step 6)
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List

log = logging.getLogger("hvacsim")

PLANT_TYPE = {"chw": "chw_plant", "hw": "hw_plant"}
KIND = {"ahu_vav_econ": "ahu", "ahu": "ahu", "doas": "doas", "vav_rh": "vav", "hw_unit_heater": "uh"}
# step order: weather station, generator plant (it decides who has power), air units, what they serve, plants
RANK = {"weather_station": 0, "gen_plant": 0.5, "doas": 0.9, "ahu_vav_econ": 1, "ahu": 1, "chw_plant": 3,
        "hw_plant": 3}


def link_water(units: List[Any], lookup: Callable[[str], Any]) -> None:
    for u in units:
        m = u.model
        conns = m.water_connections() if hasattr(m, "water_connections") else []
        for medium in ("chw", "hw"):
            key = f"{medium}_from"
            default_plant = u.cfg.get(key)
            default_branch = u.cfg.get(f"{medium}_branch")
            mine = [c for c in conns if c.medium == medium]
            if default_plant and not mine:
                coil = {"chw": "chilled water coil", "hw": "hot water coil"}[medium]
                raise SystemExit(f"{u.name}: {key} {default_plant!r} but the unit has no {coil}")
            for c in mine:
                name = c.plant_name or default_plant
                if not name:
                    continue
                try:
                    plant = lookup(name)
                except KeyError:
                    log.warning("%s: %s %r is not on this host - using its fixed %s supply parameters",
                                u.name, key, name, medium.upper())
                    continue
                if plant.model.TYPE != PLANT_TYPE[medium]:
                    raise SystemExit(f"{u.name}: {key} must name a {PLANT_TYPE[medium]} ({name!r} is a "
                                     f"{plant.model.TYPE})")
                tag = str(c.branch_tag or default_branch or plant.model.branches[0]["tag"])
                branch = next((b for b in plant.model.branches if b["tag"].lower() == tag.lower()), None)
                if branch is None:
                    raise SystemExit(f"{u.name}: {medium}_branch {tag!r} is not a branch of {name} "
                                     f"({[b['tag'] for b in plant.model.branches]})")
                plant.model.connect_water(c, branch, u.name, KIND.get(m.TYPE, m.TYPE))
                c.plant, c.branch = plant.model, branch
                setattr(m, f"{medium}_plant", plant.model)
                setattr(u, f"{medium}_plant", plant)


def link_air(units: List[Any], lookup: Callable[[str], Any]) -> None:
    """`served_by: <unit>`: the unit sits in that unit's duct (VAV boxes)."""
    for u in units:
        name = u.cfg.get("served_by")
        if not name:
            continue
        try:
            ahu = lookup(name)
        except KeyError:
            raise SystemExit(f"{u.name}: served_by {name!r} is not an instance on this host")
        if not hasattr(ahu.model, "boxes"):
            ahu.model.boxes = []
        u.model.supply = ahu.model
        ahu.model.boxes.append(u.model)
        u.served_by = ahu


def order(units: List[Any]) -> None:
    units.sort(key=lambda u: RANK.get(u.model.TYPE, 2))


def link_all(units: List[Any], lookup: Callable[[str], Any]) -> None:
    """Every connection, then the step order."""
    link_air(units, lookup)
    order(units)
    link_water(units, lookup)


def lookup_in(units: List[Any]) -> Callable[[str], Any]:
    by_name: Dict[str, Any] = {u.name: u for u in units}

    def lookup(name: str) -> Any:
        if name not in by_name:
            raise KeyError(name)
        return by_name[name]
    return lookup
