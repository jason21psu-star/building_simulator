"""
Water connections (docs/AHU_SECTIONS_DESIGN.md, section 5).

Every coil a plant feeds is one WaterConnection, whatever equipment it belongs
to (an air unit's coil section, a VAV box's reheat coil, a unit heater).  The
plants see only this interface:

    plant reads   conn.design_gpm(), conn.flow(), conn.return_t(), conn.load_btuh()
    plant writes  conn.set_supply(supply_t, dp_pct)     (branch supply temperature, DP as % of design)

The equipment owns the rule for its return water temperature (e.g. a stopped
coil returns the supply temperature).  Until a plant writes to it, a connection's
supply is None and the equipment uses its own fixed parameters.
"""

from __future__ import annotations

from typing import Any, Callable, Optional


class WaterConnection:
    def __init__(self, owner: Any, medium: str, label: str, *,
                 design_gpm: Callable[[], float], flow: Callable[[], float], return_t: Callable[[], float],
                 load_btuh: Callable[[], float], apply: Optional[Callable[[float, float], None]] = None,
                 plant: Optional[str] = None, branch: Optional[str] = None):
        if medium not in ("hw", "chw"):
            raise ValueError(f"{label}: water connection medium must be hw or chw, not {medium!r}")
        self.owner, self.medium, self.label = owner, medium, label
        self.design_gpm, self.flow, self.return_t, self.load_btuh = design_gpm, flow, return_t, load_btuh
        self._apply = apply
        self.plant_name, self.branch_tag = plant, branch      # per-coil `from` / `branch` (None: the unit's)
        self.plant = None                                      # the plant model feeding it (set when linked)
        self.branch = None
        self.supply_t: Optional[float] = None
        self.dp_pct: Optional[float] = None

    def set_supply(self, supply_t: float, dp_pct: float) -> None:
        self.supply_t, self.dp_pct = supply_t, dp_pct
        if self._apply is not None:
            self._apply(supply_t, dp_pct)

    @property
    def connected(self) -> bool:
        return self.plant is not None

    def __repr__(self) -> str:
        where = f" <- {self.branch['tag']}" if self.branch else ""
        return f"<WaterConnection {self.label} {self.medium}{where}>"
