"""
BAS points file: the object names the simulator looks up in the BAS
controllers (docs/BAS_POINTS_DESIGN.md).

One CSV per host lists every point the simulator writes into the BAS:

    unit,signal,object_name,object,description
    AHU-1,ma_temp,ma_temp_1,,Mixed air temperature

- `unit` + `signal` identify the point.
- `object_name` is the BACnet object name looked up in the controller.
- `object` (optional) is a fixed object ID, e.g. analog-input,7, used
  instead of the name.
- `description` is free text.

Which controller a point is written to is NOT in this file; it is set in the
host YAML, vav_schedule.csv and the plant CSVs.

Templates and the plants give every point a vendor-neutral base name
(ma_temp, b1_alarm). A point with no row keeps its base name and is reported;
a row for a point that doesn't exist stops the host.
"""

from __future__ import annotations

import csv
import io
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import ConfigError

log = logging.getLogger("hvacsim")

COLUMNS = ["unit", "signal", "object_name", "object", "description"]
HEADER_COMMENT = ("# BAS points: the object names the simulator looks up in the BAS controllers. "
                  "Edit object_name, or set object to a fixed object ID such as analog-input,7. "
                  "After adding equipment, refresh with: python -m hvacsim HOST.yaml --export-bas-points THIS-FILE")

Key = Tuple[str, str]


class PointsFileError(ConfigError):
    """A bad row or a row for a point that doesn't exist (the host refuses to start)."""


def _rows(text: str) -> List[Dict[str, str]]:
    # comment lines may come before the header (the export writes one there)
    lines = text.splitlines()
    while lines and lines[0].lstrip().lstrip('"').startswith("#"):
        lines.pop(0)
    return list(csv.DictReader(io.StringIO("\n".join(lines))))


class PointsFile:
    def __init__(self, path: Path, rows: Dict[Key, Dict[str, str]], lines: Dict[Key, int]):
        self.path = path
        self.rows = rows
        self.lines = lines                     # key -> data row number, for messages
        self.used: set = set()

    @classmethod
    def load(cls, path: Path) -> "PointsFile":
        from .bacnet_io import parse_objid
        if not path.is_file():
            raise PointsFileError(f"BAS points file not found: {path}")
        rows: Dict[Key, Dict[str, str]] = {}
        lines: Dict[Key, int] = {}
        data = _rows(path.read_text(encoding="utf-8-sig"))
        if data and not {"unit", "signal", "object_name"} <= set(k.strip() for k in data[0] if k):
            raise PointsFileError(f"{path.name}: needs a header row with unit, signal, object_name (and object, description)")
        for n, raw in enumerate(data, start=1):
            row = {(k or "").strip(): (v or "").strip() for k, v in raw.items() if k}
            unit, signal = row.get("unit", ""), row.get("signal", "")
            if not unit or unit.startswith("#"):
                continue
            where = f"{path.name} row {n} ({unit}, {signal})"
            if not signal:
                raise PointsFileError(f"{where}: no signal")
            if not row.get("object_name") and not row.get("object"):
                raise PointsFileError(f"{where}: needs an object_name or an object")
            if row.get("object"):
                try:
                    parse_objid(row["object"])
                except Exception as err:
                    raise PointsFileError(f"{where}: object {row['object']!r} is not an object ID "
                                          f"like analog-input,7 ({err})") from None
            key = (unit, signal)
            if key in rows:
                raise PointsFileError(f"{where}: same unit and signal as row {lines[key]}")
            rows[key], lines[key] = row, n
        return cls(path, rows, lines)

    def lookup(self, unit: str, signal: str) -> Optional[Dict[str, str]]:
        key = (unit, signal)
        if key in self.rows:
            self.used.add(key)
            return self.rows[key]
        return None

    def check_unused(self, units_on_host) -> List[str]:
        """Rows that matched no point (design Q5, refined in the build).

        - A row for a unit that isn't on this host (commented out of the YAML,
          or a cut-down host) is skipped; the units are returned for one warning.
        - A row for a unit that IS on the host but names no point of it is a
          typo or a renamed signal: the host stops."""
        units_on_host = set(units_on_host)
        unused = [k for k in self.rows if k not in self.used]
        bad = [k for k in unused if k[0] in units_on_host]
        if bad:
            bad.sort(key=lambda k: self.lines[k])
            shown = "; ".join(f"row {self.lines[k]} ({k[0]}, {k[1]})" for k in bad[:10])
            more = f" and {len(bad) - 10} more" if len(bad) > 10 else ""
            raise PointsFileError(
                f"{self.path.name}: {len(bad)} row(s) name a signal that unit doesn't write to the BAS: "
                f"{shown}{more}. Check the signal, or refresh the file with --export-bas-points.")
        return sorted({k[0] for k in unused if k[0] not in units_on_host})

def resolve(write: Dict[str, Any], unit: str, points: Optional[PointsFile]) -> Tuple[Optional[str], Optional[str], Optional[bool]]:
    """(object_name, fixed object, in_file) for one controller write.

    in_file is None when the host has no points file, False when the point
    has no row (it keeps its base name)."""
    base_name, fixed = write.get("object_name") or None, write.get("object") or None
    if points is None:
        return base_name, fixed, None
    row = points.lookup(unit, write["signal"])
    if row is None:
        return base_name, fixed, False
    if row.get("object"):
        return row.get("object_name") or None, row["object"], True
    return row["object_name"], None, True


def write_file(path: Path, rows: List[Dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        csv.writer(fh, lineterminator="\n").writerow([HEADER_COMMENT])   # one quoted cell in a spreadsheet
        w = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in COLUMNS})


def export(host, path: Path) -> str:
    """Write every point of a host built WITHOUT its points file, keeping the
    names already in `path`. Returns a summary."""
    existing = PointsFile.load(path) if path.is_file() else None
    rows, seen = [], set()
    for u in host.units:
        for link in u.all_links():
            for p in link.points:
                key = (u.name, p.signal)
                seen.add(key)
                try:
                    desc = u.model.signal_def(p.signal).description or p.name
                except Exception:
                    desc = p.name
                old = existing.rows.get(key) if existing else None
                if old:
                    rows.append({"unit": u.name, "signal": p.signal, "object_name": old.get("object_name", ""),
                                 "object": old.get("object", ""), "description": old.get("description") or desc})
                else:
                    rows.append({"unit": u.name, "signal": p.signal, "object_name": p.object_name or "",
                                 "object": "" if p.object_name else (_objid_text(p.fixed_objid) or ""),
                                 "description": desc})
    dropped = sorted(k for k in (existing.rows if existing else {}) if k not in seen)
    kept = sum(1 for r in rows if existing and (r["unit"], r["signal"]) in existing.rows)
    write_file(path, rows)
    text = f"{path}: {len(rows)} points ({kept} kept, {len(rows) - kept} added with their base name)"
    if dropped:
        text += f"; {len(dropped)} row(s) dropped (no such point): " + ", ".join(f"{u} {s}" for u, s in dropped)
    return text


def _objid_text(objid) -> Optional[str]:
    if objid is None:
        return None
    from .bacnet_io import objid_text
    return objid_text(objid)
