"""
Load a simulator host config.

A host is one machine / one IP address.  It runs a BACnet router to a virtual
network, and every equipment instance is its own BACnet device on that
virtual network.

    host:       router device, IP address, network numbers, speed
    web:        web page port
    instances:  list of equipment instances; each normally references a
                template (shared points list) and overrides what differs

Template strings may contain {placeholders} filled from the instance's
`vars` plus {name}, {mac} and {device_instance}.  For example
`object_name: "fan_amps_{n}"` with `vars: {n: 2}` becomes `fan_amps_2`.
"""

from __future__ import annotations

import copy
import csv
import string
from pathlib import Path
from typing import Any, Dict, List

import yaml

LIST_KEYS = ("commands", "monitor")


class ConfigError(ValueError):
    pass


def _deep_merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class _Vars(dict):
    def __missing__(self, key):
        raise ConfigError(f"template placeholder {{{key}}} has no value; add it to the instance's vars")


def _substitute(obj: Any, values: Dict[str, Any]) -> Any:
    if isinstance(obj, str):
        if "{" not in obj:
            return obj
        result = string.Formatter().vformat(obj, (), _Vars(values))
        # keep numbers numeric when the whole string was a placeholder
        if obj.strip().startswith("{") and obj.strip().endswith("}") and result.lstrip("-").isdigit():
            return int(result)
        return result
    if isinstance(obj, list):
        return [_substitute(x, values) for x in obj]
    if isinstance(obj, dict):
        return {k: _substitute(v, values) for k, v in obj.items()}
    return obj


def load_host_config(path: str, require_points_file: bool = True) -> Dict[str, Any]:
    path_obj = Path(path)
    cfg = yaml.safe_load(path_obj.read_text()) or {}
    if "host" not in cfg or "instances" not in cfg:
        raise ConfigError(f"{path}: needs 'host' and 'instances' sections")
    expanded: List[Dict[str, Any]] = []
    for inst in cfg["instances"]:
        if "schedule" in inst:
            expanded.extend(expand_schedule(inst, path_obj.parent))
        else:
            expanded.append(inst)
    cfg["instances"] = [resolve_instance(inst, path_obj.parent, i) for i, inst in enumerate(expanded)]
    if cfg["host"].get("bas_points"):           # BAS points file, relative to the host config
        points = (path_obj.parent / str(cfg["host"]["bas_points"])).resolve()
        if require_points_file and not points.is_file():
            raise ConfigError(f"{path}: host.bas_points file not found: {points}")
        cfg["host"]["bas_points"] = str(points)
    validate(cfg)
    from . import navigation
    cfg["navigation"] = navigation.load(cfg, path_obj.parent)     # page tab order (docs/NAVIGATION_DESIGN.md)
    return cfg


# CSV schedule columns that aren't equipment parameters
SCHEDULE_COLUMNS = {
    "tag": "name",
    "sim_device": "device_instance",
    "mac": "mac",
    "controller_device": "controller.device_instance",
    "controller_address": "controller.address",
    "description": "description",
}


def expand_schedule(entry: Dict[str, Any], base_dir: Path) -> List[Dict[str, Any]]:
    """
    Expand a `schedule:` entry (a CSV equipment schedule) into one instance per row.

    Columns: tag, sim_device, mac, controller_device, [controller_address], [description];
    every other column is an equipment parameter of the template (e.g. box_max_cfm,
    zone_type).  Blank cells keep the template value.  The rest of the entry
    (template, served_by, ...) applies to every row.
    """
    path = (base_dir / entry["schedule"]).resolve()
    if not path.is_file():
        raise ConfigError(f"schedule file not found: {path}")
    common = {k: v for k, v in entry.items() if k != "schedule"}
    out: List[Dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "tag" not in [c.strip() for c in reader.fieldnames]:
            raise ConfigError(f"{path.name}: needs a header row with at least a 'tag' column")
        for line_no, row in enumerate(reader, start=2):
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            if not row.get("tag") or row["tag"].startswith("#"):
                continue
            inst = copy.deepcopy(common)
            params: Dict[str, Any] = {}
            for col, value in row.items():
                if value == "" or not col:
                    continue
                target = SCHEDULE_COLUMNS.get(col)
                if target is None:
                    params[col] = _number(value)
                elif target.startswith("controller."):
                    key = target.split(".", 1)[1]
                    inst.setdefault("controller", {})[key] = _number(value) if key == "device_instance" else value
                elif target in ("device_instance", "mac"):
                    try:
                        inst[target] = int(value)
                    except ValueError:
                        raise ConfigError(f"{path.name} line {line_no}: {col} must be a number, got {value!r}")
                else:
                    inst[target] = value
            if params:
                inst.setdefault("equipment", {}).setdefault("params", {}).update(params)
            inst["_schedule"] = f"{path.name}:{line_no}"
            out.append(inst)
    if not out:
        raise ConfigError(f"{path.name}: no rows")
    return out


def _number(text: str) -> Any:
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return text


PLANT_SCHEDULES = ("chillers", "boilers", "generators", "ats", "primary_pumps", "secondary_pumps", "condenser_pumps",
                   "cooling_towers", "tanks", "branches")


def read_csv_rows(path: Path) -> List[Dict[str, Any]]:
    """Rows of an equipment schedule: blank cells dropped, '#' rows skipped, numbers converted."""
    if not path.is_file():
        raise ConfigError(f"schedule file not found: {path}")
    rows: List[Dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "tag" not in [c.strip() for c in reader.fieldnames]:
            raise ConfigError(f"{path.name}: needs a header row with at least a 'tag' column")
        for row in reader:
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            if not row.get("tag") or row["tag"].startswith("#"):
                continue
            rows.append({k: (_number(v) if k != "tag" else v) for k, v in row.items() if k and v != ""})
    return rows


def expand_plant(merged: Dict[str, Any], base_dir: Path) -> None:
    """
    Read a plant's equipment schedules (one CSV per equipment type) into
    merged['plant_layout'] and list the BACnet devices the plant presents
    (one per chiller, one I/O device per BAS controller) in merged['devices'].
    """
    plant = merged.get("plant") or {}
    layout: Dict[str, Any] = {}
    for key in PLANT_SCHEDULES:
        ref = plant.get(key)
        if ref is None:
            continue
        if isinstance(ref, list):
            layout[key] = ref
        else:
            layout[key] = read_csv_rows((base_dir / str(ref)).resolve())
        if not layout[key] and key not in ("tanks", "branches"):
            raise ConfigError(f"{merged.get('name')}: plant.{key} has no rows")
    if plant.get("header_sensors"):
        layout["header_sensors"] = plant["header_sensors"]
    merged["plant_layout"] = layout
    devices = []
    for c in (layout.get("chillers") or []) + (layout.get("boilers") or []):
        for k in ("sim_device", "mac"):
            if k not in c:
                raise ConfigError(f"{merged.get('name')}: {c.get('tag')} needs {k} (its BACnet device)")
        devices.append({"name": str(c["tag"]), "device_instance": int(c["sim_device"]), "mac": int(c["mac"])})
    for ctl, d in (plant.get("io_devices") or {}).items():
        devices.append({"name": f"{merged.get('name')}-IO-{ctl}", "device_instance": int(d["device_instance"]),
                        "mac": int(d["mac"]), "controller": int(ctl)})
    merged["devices"] = devices


def resolve_instance(inst: Dict[str, Any], base_dir: Path, index: int) -> Dict[str, Any]:
    inst = dict(inst)
    merged: Dict[str, Any] = {}
    if "template" in inst:
        tpath = (base_dir / inst.pop("template")).resolve()
        merged = yaml.safe_load(tpath.read_text()) or {}
        merged["_template"] = str(tpath)
    # list sections given on the instance replace the template's list; add_<key> appends to it
    for key in LIST_KEYS:
        if key in inst:
            merged[key] = inst.pop(key)
    for key in ("commands", "monitor"):
        if f"add_{key}" in inst:
            merged[key] = list(merged.get(key) or []) + list(inst.pop(f"add_{key}") or [])
    ctl = inst.get("controller")
    if isinstance(ctl, dict) and "add_writes" in ctl:
        ctl = dict(ctl)
        extra = list(ctl.pop("add_writes") or [])
        inst["controller"] = ctl
        merged.setdefault("controller", {})
        merged["controller"]["writes"] = list(merged["controller"].get("writes") or []) + extra
    merged = _deep_merge(merged, inst)

    if "name" not in merged:
        raise ConfigError(f"instance #{index + 1} needs a name")
    if "plant" in merged:
        # a plant is several BACnet devices (chillers + I/O devices), not one
        expand_plant(merged, base_dir)
        return merged
    merged.setdefault("mac", index + 1)
    if "device_instance" not in merged:
        raise ConfigError(f"instance {merged['name']} needs a device_instance")
    values = {
        "name": merged["name"],
        "mac": merged["mac"],
        "device_instance": merged["device_instance"],
        **(merged.get("vars") or {}),
    }
    return _substitute(merged, values)


def validate(cfg: Dict[str, Any]) -> None:
    host = cfg["host"]
    for key in ("name", "device_instance", "address", "ip_network", "virtual_network"):
        if key not in host:
            raise ConfigError(f"host.{key} is required")
    if int(host["ip_network"]) == int(host["virtual_network"]):
        raise ConfigError("host.ip_network and host.virtual_network must be different network numbers")
    for key in ("ip_network", "virtual_network"):
        if not 1 <= int(host[key]) <= 65534:
            raise ConfigError(f"host.{key} must be 1-65534")

    seen_names, seen_dev, seen_mac = set(), {int(host["device_instance"])}, set()
    insts: List[Dict[str, Any]] = cfg["instances"]
    if not insts:
        raise ConfigError("at least one instance is required")
    for inst in insts:
        name = inst["name"]
        if name in seen_names:
            raise ConfigError(f"duplicate instance name {name}")
        seen_names.add(name)
        devs = inst["devices"] if "plant" in inst else [
            {"name": name, "device_instance": inst["device_instance"], "mac": inst["mac"]}]
        for d in devs:
            dev, mac = int(d["device_instance"]), int(d["mac"])
            if dev in seen_dev:
                raise ConfigError(f"{d['name']}: device instance {dev} is already used on this host")
            if not 1 <= mac <= 254:
                raise ConfigError(f"{d['name']}: mac must be 1-254")
            if mac in seen_mac:
                raise ConfigError(f"{d['name']}: mac {mac} is already used on this host")
            seen_dev.add(dev)
            seen_mac.add(mac)
        if "equipment" not in inst or "type" not in inst["equipment"]:
            raise ConfigError(f"{name}: equipment.type is required (usually from the template)")
        ctl = inst.get("controller") or {}
        if ctl.get("writes") and "device_instance" not in ctl:
            raise ConfigError(f"{name}: controller.device_instance is required when controller.writes are configured")
        for w in ctl.get("writes", []) or []:
            if not (w.get("object_name") or w.get("object")):
                raise ConfigError(f"{name}: controller write for {w.get('signal')} needs object_name or object")
