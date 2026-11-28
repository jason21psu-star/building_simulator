"""
Page navigation: display order, systems and overview key values (docs/NAVIGATION_DESIGN.md).

The page shows units in a display order that is separate from the step order the
physics needs (connections.order):

    categories   from the navigation file (configs/navigation.yaml): a unit is in the
                 first category listing its name under `units`, else the first listing
                 its equipment type, else "Other" at the end
    order        category, then the category's `units` list, then host config order
    systems      every unit is in one system, the group the page shows as a top tab:
                   - a unit with `served_by` (VAV boxes) is in its air handler's system
                   - `system: <unit>` on an instance puts it under that unit;
                     `system: <name>` (not a unit) puts it in a shared system of that name
                   - standalone units of a category with `group: <name>` share one system
                     of that name when there are two or more of them
                   - every other unit is its own system (air handlers, plants, ...)
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

log = logging.getLogger("hvacsim")

DEFAULT_FILE = "navigation.yaml"
# the same as configs/navigation.yaml: used when a host has no navigation file
DEFAULT_CATEGORIES: List[Dict[str, Any]] = [
    {"name": "Site", "types": ["weather_station", "gen_plant"]},
    {"name": "Plants", "types": ["chw_plant", "hw_plant"]},
    {"name": "Air", "types": ["ahu_vav_econ", "ahu", "doas"]},
    {"name": "Zones", "types": ["vav_rh"], "group": "Zones"},
    {"name": "Heating", "types": ["hw_unit_heater"], "group": "Unit heaters"},
    {"name": "Drives", "types": ["vfd_fan"], "group": "Drives"},
]
OTHER = "Other"


class NavigationError(SystemExit):
    pass


def check_categories(cats: Any, where: str = "navigation") -> List[Dict[str, Any]]:
    if not isinstance(cats, list) or not cats:
        raise NavigationError(f"{where}: needs a non-empty `categories` list")
    seen = set()
    out = []
    for i, c in enumerate(cats):
        if not isinstance(c, dict) or not str(c.get("name") or "").strip():
            raise NavigationError(f"{where}: category {i + 1} needs a name")
        name = str(c["name"]).strip()
        if name.lower() in seen:
            raise NavigationError(f"{where}: category {name!r} is listed twice")
        seen.add(name.lower())
        extra = set(c) - {"name", "types", "units", "group"}
        if extra:
            raise NavigationError(f"{where}: category {name!r} has unknown keys {sorted(extra)}")
        out.append({"name": name, "types": [str(t) for t in c.get("types") or []],
                    "units": [str(u) for u in c.get("units") or []],
                    "group": str(c["group"]) if c.get("group") else None})
    return out


def load(cfg: Dict[str, Any], config_dir: Optional[Path]) -> List[Dict[str, Any]]:
    """The host's categories: `web.navigation`, else navigation.yaml next to the host config,
    else the built-in defaults."""
    name = (cfg.get("web") or {}).get("navigation")
    path = None
    if config_dir is not None:
        path = Path(config_dir) / (name or DEFAULT_FILE)
    elif name:
        path = Path(name)
    if path is None or not path.is_file():
        if name:
            raise NavigationError(f"navigation file not found: {path}")
        return check_categories(DEFAULT_CATEGORIES)
    data = yaml.safe_load(path.read_text()) or {}
    return check_categories(data.get("categories"), str(path))


class Navigation:
    """Display order and systems for a set of units (anything with .name, .cfg, .model.TYPE)."""

    def __init__(self, units: List[Any], categories: Optional[List[Dict[str, Any]]] = None,
                 config_order: Optional[Dict[str, int]] = None):
        cats = check_categories(categories if categories is not None else DEFAULT_CATEGORIES)
        names = {u.name for u in units}
        cfg_idx = config_order or {u.name: i for i, u in enumerate(units)}
        listed = [n for c in cats for n in c["units"]]
        for n in listed:
            if n not in names:
                log.warning("navigation: unit %r in a category's units list is not on this host", n)

        # categories
        self.category: Dict[str, str] = {}
        rank: Dict[str, tuple] = {}
        for u in units:
            ci, pos = None, None
            for i, c in enumerate(cats):
                if u.name in c["units"]:
                    ci, pos = i, c["units"].index(u.name)
                    break
            if ci is None:
                ci = next((i for i, c in enumerate(cats) if u.model.TYPE in c["types"]), None)
            cat = cats[ci]["name"] if ci is not None else OTHER
            self.category[u.name] = cat
            rank[u.name] = (ci if ci is not None else len(cats), 0 if pos is not None else 1,
                            pos if pos is not None else 0, cfg_idx.get(u.name, 1 << 30))
        self.order: List[str] = sorted(names, key=lambda n: rank[n])
        self.rank = {n: i for i, n in enumerate(self.order)}
        groups = {c["name"]: c["group"] for c in cats}

        # parents: `system: <unit>`, else `served_by`
        self.parent: Dict[str, Optional[str]] = {}
        shared_name: Dict[str, str] = {}
        for u in units:
            sys_key = u.cfg.get("system")
            p = None
            if sys_key:
                if sys_key in names and sys_key != u.name:
                    p = sys_key
                elif sys_key == u.name:
                    raise NavigationError(f"{u.name}: system names itself")
                else:
                    shared_name[u.name] = str(sys_key)
            elif u.cfg.get("served_by") in names:
                p = u.cfg["served_by"]
            self.parent[u.name] = p

        def root(n: str) -> str:
            seen = set()
            while self.parent.get(n) and n not in seen:
                seen.add(n)
                n = self.parent[n]
            if n in seen:
                raise NavigationError(f"navigation: `system` / `served_by` loop through {n}")
            return n

        has_children = {p for p in self.parent.values() if p}
        # standalone units of a grouped category share a system when there are two or more
        standalone: Dict[str, List[str]] = {}
        for n in self.order:
            if self.parent[n] or n in has_children or n in shared_name:
                continue
            g = groups.get(self.category[n])
            if g:
                standalone.setdefault(g, []).append(n)
        for g, members in standalone.items():
            if len(members) >= 2:
                for n in members:
                    shared_name.setdefault(n, g)

        # systems
        self.system: Dict[str, str] = {}
        for n in self.order:
            r = root(n)
            self.system[n] = shared_name.get(r, r)
        clash = {s for s in shared_name.values() if s in names}
        if clash:
            raise NavigationError(f"navigation: shared system name {sorted(clash)} is also a unit name")
        systems: Dict[str, Dict[str, Any]] = {}
        for n in self.order:
            s = self.system[n]
            if s not in systems:
                systems[s] = {"name": s, "head": s if s in names else None, "units": []}
            systems[s]["units"].append(n)
        for s in systems.values():                      # the head first, then display order
            if s["head"]:
                s["units"].sort(key=lambda n: (n != s["head"], self.rank[n]))
        # air links the drawings link to: inlet_from (oa_from), exhaust_from (space_of), supply_to
        self.links: Dict[str, Dict[str, Any]] = {n: {} for n in names}
        for x in units:
            for key, out in (("oa_from", "inlet_from"), ("space_of", "exhaust_from")):
                v = x.cfg.get(key)
                if v in names:
                    self.links[x.name][out] = v
                    if key == "oa_from":
                        self.links[v]["supply_to"] = x.name
        self.children: Dict[str, List[str]] = {n: [c for c in self.order if self.parent[c] == n] for n in names}
        self.systems: List[Dict[str, Any]] = sorted(systems.values(), key=lambda s: min(self.rank[n] for n in s["units"]))

    def info(self, name: str) -> Dict[str, Any]:
        return {"category": self.category[name], "system": self.system[name], "parent": self.parent[name],
                "children": self.children[name], "links": self.links[name]}


# ----------------------------------------------------------------------------- overview key values

def key_spec(model: Any, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The unit's overview values: the instance's `overview:` list, else the model's KEY."""
    over = cfg.get("overview")
    if over:
        return [{"signal": str(k["signal"]), "label": str(k.get("label", "")), "units": str(k.get("units", "")),
                 "digits": int(k.get("digits", 1))} for k in over]
    out = []
    for k in getattr(model, "KEY", ()):
        sig, label, units, digits = (list(k) + ["", "", 1])[:4]
        out.append({"signal": sig, "label": label, "units": units, "digits": digits})
    return out


def key_values(model: Any, spec: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """[{label, text}] for the overview; a missing signal is left out.
    Booleans: `units` is "true text|false text" (default ON|OFF)."""
    out = []
    for k in spec:
        v = model.signals.get(k["signal"])
        if v is None:
            continue
        if isinstance(v, bool):
            if "|" in k["units"]:                       # "occupied|unoccupied": the text alone
                on, _, off = k["units"].partition("|")
                if on if v else off:
                    out.append({"label": "", "text": on if v else off})
            else:
                out.append({"label": k["label"], "text": "ON" if v else "OFF"})
            continue
        if isinstance(v, (int, float)):
            d = int(k["digits"])
            text = f"{v:,.{d}f}" + (f" {k['units']}" if k["units"] else "")
        else:
            text = str(v)
        out.append({"label": k["label"], "text": text})
    return out
