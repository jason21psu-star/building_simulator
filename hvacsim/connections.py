"""
Connections between units (docs/AHU_SECTIONS_DESIGN.md, section 5).

Resolved here, in one place, for the host and for anything that builds a set of
units without BACnet (golden traces, tests).  A unit is anything with `.name`,
`.cfg` (its host config entry) and `.model`.

    water   every water connection a model offers (water_connections()) is fed
            from a plant branch: the coil's own `from` / `branch`, else the unit's
            `chw_from` / `chw_branch` or `hw_from` / `hw_branch`
    air     `served_by: <unit>`: VAV boxes in that unit's duct; their zones return to it
            `oa_from: <unit>` on an air handler: that unit's supply duct (a DOAS) feeds this
              unit's ducted inlet into its mixing plenum
            `space_of: <unit>` on a DOAS: its exhaust draws from that unit's space (zone air,
              building pressure)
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
    warned = set()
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
                    if (u.name, name) not in warned:
                        warned.add((u.name, name))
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
    for u in units:
        name = u.cfg.get("oa_from")
        if name:
            _link_inlet(u, name, lookup)
        name = u.cfg.get("space_of")
        if name:
            try:
                owner = lookup(name)
            except KeyError:
                log.warning("%s: space_of %r is not on this host - exhausting from its own space", u.name, name)
                continue
            if not hasattr(owner.model, "exhausters") or not hasattr(u.model, "space_owner"):
                raise SystemExit(f"{u.name}: space_of must name an air unit, and {u.name} must be one")
            u.model.space_owner = owner.model
            owner.model.exhausters.append(u.model)


def _link_inlet(u: Any, name: str, lookup: Callable[[str], Any]) -> None:
    """oa_from: another unit's supply duct into this unit's ducted inlet."""
    inlets = getattr(u.model, "inlets", None)
    if not inlets:
        raise SystemExit(f"{u.name}: oa_from {name!r} needs a ducted_inlet section on {u.name} "
                         f"(unit: {{add: [{{after: ma, type: ducted_inlet, tag: doas}}]}})")
    try:
        src = lookup(name)
    except KeyError:
        log.warning("%s: oa_from %r is not on this host - its ducted inlet gets no air", u.name, name)
        return
    duct = getattr(src.model, "duct", None)
    if duct is None or getattr(duct, "terminal", "vav") == "vav":
        raise SystemExit(f"{u.name}: oa_from {name!r} must name a unit whose duct has a fixed outlet (a DOAS)")
    if getattr(src.model, "feeds", None) is not None:
        raise SystemExit(f"{u.name}: {name} already feeds another unit's inlet")
    inlet = next((i for i in inlets if i.source is None), None)
    if inlet is None:
        raise SystemExit(f"{u.name}: every ducted inlet is already fed")
    inlet.source = src.model
    src.model.feeds = inlet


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
