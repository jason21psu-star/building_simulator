"""
Air units built from sections (docs/AHU_SECTIONS_DESIGN.md).

A unit is a spec: an ordered supply path, an optional return path, a space and a
safety chain.  AirUnit runs the sections in path order each step:

  safety chain -> drives -> actuators -> terminals -> supply solve -> intake / return solve
  -> air through the sections -> safeties -> the space

The airflow solve keeps today's AHU structure (section 3 of the design): a bisection
on duct static for the supply (fans against the internal losses and the terminals),
then the intake / return side.

Presets: AHU_VAV_ECON is AHU-1 (equipment type ahu_vav_econ, docs/AHU_DESIGN.md).
Type `ahu` takes its spec from the `unit` parameter, whole or as overrides of a preset:
    unit: {preset: ahu_vav_econ, sections: {ph: {gpm: 30}}, add: [{after: ma, type: ...}]}
"""

from __future__ import annotations

import copy
import datetime as _dt
import json
from typing import Any, Dict, List, Optional

from .. import psychro
from .base import EquipmentModel, FaultDef, ParamInfo, SignalDef
from .components.airside import SENSIBLE
from .components.drives import param_items as drive_param_items
from .components.airside import damper_fraction, ssq
from .components.sections import (SECTION_TYPES, AirState, Damper, Duct, DuctedInlet, EnergyWheel, ExhaustAir, Fan,
                                   FanArray, Filter, Meta, MixingBox, Return, Space, Station, SteamHumidifierSection,
                                   WaterCoilSection)

_A = "analog"

# ----------------------------------------------------------------------------- AHU-1 (ahu_vav_econ)

AHU_VAV_ECON: Dict[str, Any] = {
    "description": "VAV AHU, economizer, 4-fan supply array, return fan",
    "design_cfm": 24000.0,
    "casing_loss": 1.45,                  # in. w.c. at design: preheat, cooling, heating, humidifier, casing
    "supply": [
        {"type": "mixing_box", "tag": "ma", "signal": "ma_dmpr"},
        {"type": "filter", "tag": "pf", "dp": "pf_dp", "clean_in": 0.35, "label": "Prefilter differential pressure"},
        {"type": "water_coil", "tag": "ph", "valve": "ph_vlv", "fault_prefix": "ph", "medium": "hw", "fail": "open",
         "wire_fault": True, "gpm": 26.0, "ewt": 140.0, "eat": 35.0, "lat": 50.0, "capacitance": 300.0,
         "name": "Preheat coil", "label": "Preheat", "group": "Preheat", "short": "PH"},
        {"type": "station", "sensors": [
            {"name": "ma_temp", "kind": "averaging", "label": "Mixed air temp (averaging, after preheat)",
             "offset_fault": "mat_offset", "offset": -4.0, "offset_text": "MAT sensor offset"},
            {"name": "frz_stat", "kind": "freezestat", "setpoint": 38.0, "stratification": 0.25}], "label": "MAT"},
        {"type": "fan_array", "tag": "sf", "fans": 4, "fan_cfm": 8000.0, "drive_model": "ach580"},
        {"type": "water_coil", "tag": "cc", "valve": "clg_vlv", "fault_prefix": "clg", "medium": "chw", "fail": "closed",
         "gpm": 180.0, "ewt": 44.0, "eat": 80.0, "lat": 53.0, "ew": 0.0112, "capacitance": 900.0,
         "name": "Cooling coil", "label": "Cooling", "group": "Cooling coil"},
        {"type": "water_coil", "tag": "hc", "valve": "htg_vlv", "fault_prefix": "htg", "medium": "hw", "fail": "closed",
         "gpm": 26.0, "ewt": 140.0, "eat": 55.0, "lat": 85.0, "cfm_share": 0.5, "capacitance": 300.0,
         "name": "Heating coil", "label": "Heating", "group": "Heating coil"},
        {"type": "steam_humidifier", "tag": "hum", "enable": "hum_enable", "valve": "hum_vlv", "capacity": 250.0,
         "high_limit": 75.0},
        {"type": "station", "sensors": [
            {"name": "sa_rh", "kind": "rh", "label": "Supply air humidity", "failed_fault": "sa_rh_failed",
             "failed_text": "SA RH sensor failed"},
            {"name": "sa_temp", "kind": "temp", "label": "Supply air temp", "offset_fault": "sat_offset",
             "offset": 4.0, "offset_text": "SAT sensor offset"},
            {"name": "sa_smoke", "kind": "smoke", "label": "SA smoke detector contact (closed = normal)",
             "alarm_fault": "sa_smoke_alarm", "alarm_text": "Supply air smoke detector in alarm"}], "label": "SAT / RH"},
        {"type": "duct", "tag": "sa", "loss_to_sensor": 1.0, "vav_min_static": 0.75,
         "high_static": {"name": "hi_static", "setpoint": 4.0}, "static_sensor": {"name": "sa_static", "at": 0.75},
         "terminals": "vav"},
    ],
    "return": [
        {"type": "return", "smoke": "ra_smoke", "co2": "ra_co2", "rh": "ra_rh", "temp": "ra_temp"},
        {"type": "fan", "tag": "rf", "label": "RF", "cfm": 22000.0, "shutoff_in": 2.4, "k_load": 0.69,
         "motor": {"motor_amps": 21.0, "motor_kw": 11.2, "max_amps": 29.4, "inertia_h": 6.0}},
    ],
    "space": {"people": 120.0, "zone_heat_sp": 70.0, "zone_heat_sp_unocc": 60.0, "initial_zone_temp": 72.0},
    "safety_chain": ["frz_stat", "hi_static", "ra_smoke", "sa_smoke"],
    "conditions": ["oat", "hw_supply_temp", "chw_supply_temp", "loop_dp_pct", "demand_override", "load_scale",
                   "filter_loading"],
}

# ----------------------------------------------------------------------------- DOAS-1 (doas)
# (A) throughout: no DOAS manual was provided (docs/AHU_SECTIONS_DESIGN.md, section 7)

DOAS: Dict[str, Any] = {
    "description": "DOAS: 100 % OA, HW preheat, energy wheel, CHW dehumidifying coil, HW reheat, supply and exhaust fans",
    "design_cfm": 5000.0,
    "casing_loss": 1.0,                   # coils and casing at design airflow, in. w.c.
    "exhaust_casing_loss": 0.5,
    "supply": [
        {"type": "damper", "tag": "oa", "signal": "oa_dmpr", "end_switch": "oa_dmpr_es", "fail": "closed",
         "c_open": 15800.0, "stroke_s": 60.0, "name": "OA damper", "short": "OA"},
        {"type": "filter", "tag": "oaf", "dp": "oaf_dp", "clean_in": 0.35, "name": "OA filter",
         "label": "OA filter differential pressure", "short": "OAF"},
        {"type": "water_coil", "tag": "phc", "valve": "ph_vlv", "fault_prefix": "ph", "medium": "hw", "fail": "open",
         "wire_fault": True, "gpm": 16.0, "ewt": 140.0, "eat": -10.0, "lat": 20.0, "capacitance": 60.0,
         "name": "Preheat coil", "label": "Preheat", "group": "Preheat coil", "short": "PH"},
        {"type": "station", "label": "PH LAT", "sensors": [
            {"name": "ph_lat", "kind": "temp", "label": "Preheat leaving air temp (entering the wheel)"}]},
        {"type": "energy_wheel", "tag": "whl", "loss": 0.6, "loss_exhaust": 0.6, "eff_sensible": 0.75,
         "eff_latent": 0.70, "rpm_max": 20.0, "rotation": "whl_rot", "exhaust_lat": "ex_lat", "dp": "whl_dp"},
        {"type": "station", "label": "WHL LAT", "sensors": [
            {"name": "whl_lat", "kind": "temp", "label": "Wheel leaving air temp (supply side)"},
            {"name": "frz_stat", "kind": "freezestat", "setpoint": 38.0, "stratification": 0.0}]},
        {"type": "water_coil", "tag": "clg", "valve": "clg_vlv", "fault_prefix": "clg", "medium": "chw", "fail": "closed",
         "gpm": 55.0, "ewt": 44.0, "eat": 82.0, "lat": 52.0, "ew": 0.0125, "capacitance": 300.0,
         "name": "Cooling coil", "label": "Cooling", "group": "Cooling coil", "short": "CHW"},
        {"type": "station", "label": "CC LAT", "sensors": [
            {"name": "cc_lat", "kind": "temp", "label": "Cooling coil leaving air temp",
             "offset_fault": "cc_lat_offset", "offset": 3.0, "offset_text": "CC LAT sensor offset"}]},
        {"type": "water_coil", "tag": "rhc", "valve": "rh_vlv", "fault_prefix": "rh", "medium": "hw", "fail": "closed",
         "gpm": 10.0, "ewt": 140.0, "eat": 52.0, "lat": 70.0, "capacitance": 150.0,
         "name": "Reheat coil", "label": "Reheat", "group": "Reheat coil", "short": "HW"},
        {"type": "fan", "tag": "sf", "label": "SF", "cfm": 5000.0, "shutoff_in": 4.0, "k_load": 0.8,
         "cfm_param": "sf_design_cfm",
         "motor": {"motor_amps": 11.0, "motor_kw": 5.6, "max_amps": 15.4, "inertia_h": 3.0}},
        {"type": "station", "label": "SAT / RH", "sensors": [
            {"name": "sa_temp", "kind": "temp", "label": "Supply air temp", "offset_fault": "sat_offset",
             "offset": 4.0, "offset_text": "SAT sensor offset"},
            {"name": "sa_rh", "kind": "rh", "label": "Supply air humidity", "failed_fault": "sa_rh_failed",
             "failed_text": "SA RH sensor failed"},
            {"name": "sa_smoke", "kind": "smoke", "label": "SA smoke detector contact (closed = normal)",
             "alarm_fault": "sa_smoke_alarm", "alarm_text": "Supply air smoke detector in alarm"}]},
        {"type": "duct", "tag": "sa", "loss_to_sensor": 0.5, "terminals": "space", "outlet_in": 0.5,
         "flow_sensor": "oa_flow", "static_sensor": {"name": "sa_static"}},
    ],
    "return": [
        {"type": "exhaust_air", "temp": "ea_temp", "rh": "ea_rh"},
        {"type": "filter", "tag": "eaf", "dp": "eaf_dp", "clean_in": 0.3, "name": "EA filter",
         "label": "EA filter differential pressure", "short": "EAF"},
        {"type": "fan", "tag": "ef", "label": "EF", "cfm": 4500.0, "shutoff_in": 2.4, "k_load": 0.7,
         "cfm_param": "ef_design_cfm",
         "motor": {"motor_amps": 7.6, "motor_kw": 3.7, "max_amps": 10.6, "inertia_h": 2.5}},
        {"type": "damper", "tag": "ea", "signal": "ea_dmpr", "end_switch": "ea_dmpr_es", "fail": "closed",
         "c_open": 14200.0, "stroke_s": 60.0, "name": "EA damper", "short": "EA"},
    ],
    "space": {"people": 30.0, "load_occ_btuh": 85000.0, "load_unocc_btuh": 17000.0, "env_ua": 625.0,
              "c_zone": 6250.0, "m_zone": 3750.0, "volume": 125000.0, "leak_cfm": 62.0, "leak_c": 8000.0},
    "safety_chain": ["frz_stat", "sa_smoke"],
    "conditions": ["oat", "chw_supply_temp", "hw_supply_temp", "loop_dp_pct", "load_scale", "oaf_loading",
                   "eaf_loading"],
}

PRESETS: Dict[str, Dict[str, Any]] = {"ahu_vav_econ": AHU_VAV_ECON, "doas": DOAS}


def resolve_spec(base: Optional[Dict[str, Any]], override: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A preset with overrides: `sections` by tag (merge), `add` after a tag, or a whole spec."""
    o = dict(override or {})
    if "preset" in o:
        name = str(o.pop("preset"))
        if name not in PRESETS:
            raise ValueError(f"unit preset {name!r} unknown; known: {sorted(PRESETS)}")
        base = PRESETS[name]
    if "supply" in o:                              # a whole spec
        base, o = {**(base or {}), **o}, {}
    if base is None:
        raise ValueError("an air unit needs a spec (unit: {supply: [...]}) or a preset (unit: {preset: ...})")
    spec = copy.deepcopy(base)
    for tag, changes in (o.pop("sections", None) or {}).items():
        sec = next((x for x in spec["supply"] + spec.get("return", []) if x.get("tag") == tag), None)
        if sec is None:
            raise ValueError(f"unit: no section tagged {tag!r} to override")
        sec.update(changes)
    for add in o.pop("add", None) or []:
        add = dict(add)
        after = add.pop("after", None)
        path = spec["supply"]
        idx = next((i for i, x in enumerate(path) if x.get("tag") == after), None)
        if idx is None:
            raise ValueError(f"unit: add after {after!r}: no supply section with that tag")
        path.insert(idx + 1, add)
    for k, v in o.items():
        spec[k] = v
    return spec


def _sections(unit, spec: Dict[str, Any]):
    def make(x):
        cls = SECTION_TYPES.get(x["type"])
        if cls is None:
            raise ValueError(f"unknown section type {x['type']!r}; known: {sorted(SECTION_TYPES)}")
        return cls(unit, x)
    supply = [make(x) for x in spec["supply"]]
    ret = [make(x) for x in spec.get("return", [])]
    space = Space(unit, {"type": "space", **(spec.get("space") or {})})
    return supply, ret, space


def build_meta(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Everything a unit declares (model inputs, signals, faults, parameters, actions), from its spec."""
    supply, ret, space = _sections(None, spec)
    m = Meta()
    m.param("design_cfm", float(spec.get("design_cfm", 24000.0)))
    for sec in supply + ret + [space]:
        sec.declare(m)
    m.param("oat", 50.0, ParamInfo("", "OA temp", "Conditions", "°F", minimum=-40, maximum=130), condition=True)
    m.param("oa_w", 0.0038)
    m.param("sensor_noise", 0.05)
    for name, units, desc in (("supply_cfm", "cubicFeetPerMinute", "Supply airflow"),
                              ("fan_lat", "degreesFahrenheit", "Fan leaving air (fan heat)"),
                              ("sa_temp_actual", "degreesFahrenheit", "True supply air temp"),
                              ("sa_dewpoint", "degreesFahrenheit", "Supply dew point"),
                              ("oat", "degreesFahrenheit", "OA temp in use")):
        m.sig(name, units, desc)
    m.sig("safety_chain_ok", "", "Safety chain to the drives' safeties input closed", "binary", True)
    m.sig("drives", "", "Drive status (json-like)", "text", "")
    m.sig("layout", "", "Sections, for the page renderer (json)", "text", "")
    m.fault("device_offline", "AHU simulator offline (no BACnet response)", "Communication")
    drive_actions = [a for a in m.actions if "." in a]
    actions = [a for a in m.actions if "." not in a]
    if any(isinstance(s, WaterCoilSection) for s in supply):
        actions.append("coil_repair")
    conditions = list(spec.get("conditions") or (["oat"] + [c for c in m.conditions if c != "oat"]))
    info = {k: m.param_info[k] for k in conditions if k in m.param_info}
    info.update({k: v for k, v in m.param_info.items() if k not in info})
    return {"INPUTS": m.inputs, "SIGNALS": m.signals, "FAULTS": m.faults, "DEFAULTS": m.defaults,
            "PARAM_INFO": info, "CONDITIONS": conditions, "ACTIONS": actions + drive_actions,
            "DESCRIPTION": spec.get("description", "Air unit built from sections")}


class AirUnit(EquipmentModel):
    TYPE = "ahu"
    # overview page values (docs/NAVIGATION_DESIGN.md section 4): (signal, label, units, digits)
    KEY = (("sa_temp", "SAT", "°F", 1), ("sa_static", "static", "in.", 2), ("supply_cfm", "", "cfm", 0),
           ("occupied", "", "occupied|unoccupied", 0))
    DESCRIPTION = "Air unit built from sections"
    MAX_SUBSTEP = 0.25
    WEATHER_PARAMS = {"oat": "oa_temp_actual", "oa_w": "oa_w_actual"}
    SPEC: Optional[Dict[str, Any]] = None           # a preset's section list
    DEFAULTS: Dict[str, Any] = {"unit": {}}

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if cls.SPEC is not None:
            for k, v in build_meta(cls.SPEC).items():
                setattr(cls, k, v)

    def __init__(self, params: Optional[Dict[str, Any]] = None, seed: Optional[int] = None):
        params = dict(params or {})
        override = params.pop("unit", None)
        self.spec = resolve_spec(self.SPEC, override) if (override or self.SPEC is None) else self.SPEC
        if override or self.SPEC is None:
            for k, v in build_meta(self.spec).items():
                setattr(self, k, v)
        self.supply, self.ret_path, self.space = _sections(self, self.spec)
        self.casing_loss = float(self.spec.get("casing_loss", 0.0))
        self.safety_chain = list(self.spec.get("safety_chain") or [])
        kinds = lambda path, cls: [s for s in path if isinstance(s, cls)]
        self.mix = next(iter(kinds(self.supply, MixingBox)), None)
        self.filters = kinds(self.supply, Filter)
        self.coils = kinds(self.supply, WaterCoilSection)
        self.hums = kinds(self.supply, SteamHumidifierSection)
        self.supply_fans = [s for s in self.supply if isinstance(s, (FanArray, Fan))]
        self.return_fans = [s for s in self.ret_path if isinstance(s, (FanArray, Fan))]
        self.return_fan = self.return_fans[0] if self.return_fans else None
        self.duct = next(iter(kinds(self.supply, Duct)), None)
        self.ret = next(iter(kinds(self.ret_path, Return)), None)
        self.stations = kinds(self.supply, Station)
        self.wheels = kinds(self.supply, EnergyWheel)
        self.inlets = kinds(self.supply, DuctedInlet)
        plain = lambda s: isinstance(s, (Filter, Damper)) and not isinstance(s, DuctedInlet)
        self.k_secs = [s for s in self.supply if plain(s)]
        self.intake = next((s for s in self.supply if isinstance(s, Damper) and not isinstance(s, DuctedInlet)), None)
        self.feeds = None                             # the ducted inlet this unit's duct feeds (oa_from on the other unit)
        self.space_owner = None                       # the unit whose space this unit's exhaust draws from (space_of)
        self.exhausters: List[Any] = []               # units whose exhaust draws from this unit's space
        self.ex_k_secs = [s for s in self.ret_path if isinstance(s, (Filter, Damper))]
        for f in self.ret_path:
            if isinstance(f, Filter):
                f.path = "exhaust"
        self.drive_secs = self.supply_fans + self.return_fans + self.wheels
        self.exhaust_casing = float(self.spec.get("exhaust_casing_loss", 0.0))
        # sections are re-declared on this instance (they keep their point names)
        meta = Meta()
        for sec in self.supply + self.ret_path + [self.space]:
            sec.declare(meta)
        if not hasattr(self, "boxes"):
            self.boxes: List[Any] = []                # simulated VAV boxes in this unit's duct (served_by)
        super().__init__(params, seed)
        self._layout = json.dumps(self.layout())
        self.signals["layout"] = self._layout

    def layout(self) -> Dict[str, Any]:
        """The section list as the page draws it (docs/AHU_SECTIONS_DESIGN.md, section 8)."""
        contacts = list(self.contacts())
        return {"supply": [s.page() for s in self.supply], "return": [s.page() for s in self.ret_path],
                "safety_chain": self.safety_chain, "contacts": contacts,
                "resets": [a for a in self.ACTIONS if "." not in a],
                "drives": dict(self.drive_labels), "mixing": self.mix is not None}

    # ------------------------------------------------------------------ setup

    def reset(self) -> None:
        self.drives: Dict[str, Any] = {}
        self.drive_p: Dict[str, Dict[str, Any]] = {}
        self.inject: Dict[str, set] = {}
        self.drive_labels: Dict[str, str] = {}
        for sec in self.supply + self.ret_path + [self.space]:
            sec.reset()
        t0 = self.p.get("initial_zone_temp", 72.0)
        self.q_s = 0.0
        self.q_e = 0.0                                # exhaust airflow (100 % OA units)
        self.p_b_own = 0.0                            # this unit's space pressure (100 % OA units)
        self.p_fan = 0.0
        self.t_mix = self.t_fan = self.t_sa = t0
        self.w_sa = self.space.wz
        self.co2_sa = 450.0
        start = self.p["clock_start"]
        self.clock0 = _dt.datetime.strptime(start, "%Y-%m-%d %H:%M") if start else _dt.datetime.now().replace(microsecond=0)
        self._occ = False

    # ------------------------------------------------------------- parameters

    def param_items(self) -> List[tuple]:
        items = super().param_items()
        for d, v in self.drives.items():
            items += drive_param_items(d, self.drive_labels[d], v)
        return items

    def param_label(self, name: str) -> str:
        if "." in name:
            d, k = name.split(".", 1)
            info = type(self.drives[d]).PARAM_INFO.get(k) if d in self.drives else None
            return f"{self.drive_labels.get(d, d)} {info.id} {info.label}" if info else name
        return super().param_label(name)

    def set_param(self, name: str, value: Any) -> None:
        if "." in name:
            d, k = name.split(".", 1)
            if d not in self.drives:
                raise KeyError(f"no drive parameter {name!r}")
            try:
                self.drive_p[d][k] = type(self.drives[d]).check_param(k, value)
            except KeyError:
                raise KeyError(f"no drive parameter {name!r}")
            return
        super().set_param(name, value)

    def action(self, name: str, value: Any = None) -> None:
        done = False
        for sec in self.supply + self.ret_path:
            if sec.action(name, value):
                done = True
                break
        if not done:
            if name == "coil_repair" and self.coils:
                for c in self.coils:
                    c.coil.repair()
            elif "." in name:
                d, key = name.split(".", 1)
                if d not in self.drives:
                    raise KeyError(name)
                self._sync_inject()
                self.drives[d].keypad(key, value)
            else:
                raise KeyError(name)
        self._publish()

    # ------------------------------------------------------------- helpers

    def aggregate_share(self) -> float:
        """Share of the design airflow still served by the aggregate VAV model (the rest is simulated boxes)."""
        covered = sum(b.p["box_max_cfm"] for b in self.boxes)
        return max(0.0, (self.p["design_cfm"] - covered) / self.p["design_cfm"])

    def return_air(self) -> tuple:
        return self.space.return_air(self.duct.q_vav if self.duct else 0.0, self._occ)

    def clock(self) -> _dt.datetime:
        return self.clock0 + _dt.timedelta(seconds=self.sim_time)

    def _occupied(self, now: _dt.datetime) -> bool:
        return self.space.occupied(now)

    def _sync_inject(self) -> None:
        for d, inj in self.inject.items():
            inj.clear()
            for k in ("overcurrent_trip", "cooling_fan_failed"):
                if self.fault(f"{d}_{k}"):
                    inj.add(k)

    def contacts(self) -> Dict[str, bool]:
        out: Dict[str, bool] = {}
        for sec in self.stations + [x for x in (self.duct, self.ret) if x is not None]:
            out.update(sec.contacts())
        return out

    def water_connections(self) -> list:
        """One connection per water coil (docs/AHU_SECTIONS_DESIGN.md, section 5)."""
        return [c.conn for c in self.coils]

    # connection hooks (docs/AHU_SECTIONS_DESIGN.md section 6; nothing connected by default)
    def exhaust_air_in(self) -> AirState:
        """Air entering the exhaust path: the space's air (another unit's, with space_of)."""
        if self.space_owner is not None:
            t, w, c = self.space_owner.return_air()
            return AirState(t, w, c)
        t, w, c = self.space.return_air(self.duct.q_vav if self.duct else 0.0, self._occ)
        return AirState(t, w, c)

    def exhaust_design_cfm(self) -> float:
        return self.return_fan.design_cfm if self.return_fan is not None else self.p["design_cfm"]

    def space_pressure(self) -> float:
        """The pressure of the space this unit supplies (in. w.c.)."""
        if self.mix is not None:
            return self.mix.p_b
        if self.space_owner is not None:
            return self.space_owner.space_pressure()
        return self.p_b_own

    def duct_target(self):
        """(conductance, back pressure) of the ducted inlet this unit's duct feeds, or None (the space)."""
        inlet = self.feeds
        if inlet is None:
            return None
        target = inlet.unit
        return inlet.conductance(), (target.mix.p_mp if target.mix is not None else 0.0)

    def space_extra_outflow(self) -> float:
        """Other units' exhaust drawn from this unit's space (space_of)."""
        return sum(max(0.0, x.q_e) for x in self.exhausters) if self.exhausters else 0.0

    def inlet_flow(self) -> float:
        return sum(i.flow() for i in self.inlets) if self.inlets else 0.0

    def inlet_streams(self) -> list:
        out = []
        for i in self.inlets:
            a = i.stream()
            if a is not None:
                out.append((i.flow(), a))
        return out

    @property
    def p_dis(self) -> float:
        return self.duct.p_dis if self.duct else 0.0

    @property
    def p_sp(self) -> float:
        return self.duct.p_sp if self.duct else 0.0

    # ----------------------------------------------------------- airflow

    def _solve_supply(self) -> None:
        """
        Fans against the duct: one bisection on the duct static at the sensor.  The
        terminals' flow at that static sets the airflow, the airflow sets the fan
        pressure needed, and the fans' delivery at that pressure must match.
        """
        p = self.p
        D = p["design_cfm"]
        speeds = {d: self.drives[d].speed_pu for sec in self.supply_fans for d in sec.names}
        k_duct = self.duct.k(D)
        k_int = sum(f.k(D) for f in self.k_secs) + (self.casing_loss + sum(s.loss_in for s in self.supply)) / D ** 2 \
            + k_duct
        suction = self.mix.suction() if self.mix is not None else 0.0
        flows, finish = self.duct.terminals(self.q_s, k_duct)

        def fans_at(P: float) -> float:
            return sum(sec.flow_at(P, speeds) for sec in self.supply_fans)

        hi = max([sec.max_pressure() for sec in self.supply_fans] + [0.0])
        psp = 0.0
        if hi > 0.01:
            lo, top = 0.0, hi
            for _ in range(40):
                mid = (lo + top) / 2.0
                q = flows(mid)
                if fans_at(suction + k_int * q * q + mid) > q:
                    lo = mid
                else:
                    top = mid
            psp = (lo + top) / 2.0
            Q = flows(psp)
        else:
            Q = 0.0                                   # no supply fan pressure: backdraft dampers shut
        P = suction + k_int * Q * Q + psp if Q > 0 else 0.0
        self.p_fan = P
        for sec in self.supply_fans:
            sec.record(P, speeds, Q > 0)
        self.q_s = Q
        self.duct.p_sp = psp
        self.duct.p_dis = psp + k_duct * Q * Q
        finish(psp, Q)

    # ------------------------------------------------------------- step

    def _step(self, h: float) -> None:
        p = self.p
        pa = psychro.p_atm(0)
        now = self.clock()
        self._occ = self.space.occupied(now)
        self._sync_inject()

        # ---------------- safety chain (contacts in series into every drive's safeties input) ----------------
        c = self.contacts()
        chain = all(c[n] for n in self.safety_chain)

        # ---------------- drives ----------------
        for sec in self.drive_secs:
            for d in sec.names:
                v = self.drives[d]
                v.powered = self.power_ok                     # ATS power (generator plant)
                v.wire(start=bool(self.inputs[f"{d}_ss"]), safeties=chain if getattr(sec, "in_chain", True) else True,
                       speed_ref=float(self.inputs[f"{d}_vfd_spd"]))
                v.step(h, sec.load_fn(d))

        # ---------------- actuators ----------------
        for sec in self.supply + self.ret_path:
            sec.actuate(h)

        # ---------------- terminals, airflow ----------------
        self.duct.update_demand(h, now, self._occ)
        self._solve_supply()
        if self.mix is not None:
            self.mix.solve()
            if self.return_fan is not None:
                self.return_fan.q = self.mix.q_r
        elif self.return_fan is not None:
            self._solve_exhaust()
        Qs = self.q_s

        # ---------------- air conditions through the unit ----------------
        t_oa, w_oa = p["oat"], p["oa_w"]
        t_ra, w_ra, co2_ra = self.return_air()            # zones + plenum gain from lights
        if self.mix is not None:
            for i in self.inlets:
                i.track(h, self.t_mix)
            a, q_coil, oa_frac = self.mix.mix(h, t_oa, w_oa, AirState(t_ra, w_ra), self.space.tz, self.space.wz,
                                              self.t_mix)
        else:
            a, q_coil, oa_frac = self._intake(h, t_oa, w_oa)
        self.t_mix = a.t
        t_pre_hum = None
        last_body = max(i for i, s in enumerate(self.supply) if not isinstance(s, (Station, Duct)))
        for i, sec in enumerate(self.supply):
            if sec is self.mix or isinstance(sec, (Duct, Damper)):
                continue
            if isinstance(sec, (FanArray, Fan)):
                fan_kw = sec.heat_kw()
                a = AirState(a.t + (fan_kw * 3412.0 / (SENSIBLE * Qs) if Qs > 100 else 0.0), a.w, a.co2)
                self.t_fan = a.t
                continue
            if isinstance(sec, Station) and i > last_body:
                continue                                  # supply air stations: set below
            if isinstance(sec, SteamHumidifierSection):
                t_pre_hum = a.t
            a = sec.air(h, a, Qs, q_coil, pa)
        t5, w5 = a.t, a.w
        if Qs < 100:
            # no airflow: the air in the unit slowly takes the coil/room temperatures
            t4 = t_pre_hum if t_pre_hum is not None else a.t
            t5 = self.t_sa + (t4 - self.t_sa) * min(1.0, h / 120.0)
        self.t_sa, self.w_sa = t5, w5
        for i, sec in enumerate(self.supply):
            if isinstance(sec, Station) and i > last_body:
                sec.air_in = AirState(t5, w5)

        # ---------------- safeties (detection) ----------------
        for st in self.stations:
            if st.freezestat() is not None:
                st.cold_spot(self.t_mix, t_oa, oa_frac)
        self.duct.detect()
        rh_sa = psychro.rh_from_w(t5, w5, pa)
        for hum in self.hums:
            hum.detect(rh_sa)

        # ---------------- the space (aggregate zones) ----------------
        if self.mix is not None:
            co2_sa = self.mix.co2_mixed(co2_ra)
            infil = max(0.0, -self.mix.q_ea)
        else:
            co2_sa = a.co2 if Qs > 100 else co2_ra
            infil = max(0.0, self.q_e - self.duct.q_vav)
        q_space = 0.0 if self.feeds is not None else self.duct.q_vav     # feeding another unit: not this space
        self.space.step(h, self._occ, q_space, AirState(t5, w5), co2_sa, t_oa, w_oa, infil, pa)
        self.co2_sa = co2_sa                              # simulated VAV zones receive this

    def _intake(self, h: float, t_oa: float, w_oa: float):
        """100 % outdoor air: OA through the intake damper; with the fans off, draft through an open damper."""
        Qs = self.q_s
        if Qs > 100.0:
            return AirState(t_oa, w_oa, 420.0), Qs, 1.0
        pos = self.intake.pos if self.intake is not None else 0.0
        share = min(1.0, damper_fraction(pos) * 1.2)
        target = self.space.tz + (t_oa - self.space.tz) * share
        t = self.t_mix + (target - self.t_mix) * min(1.0, h / 300.0)
        w = self.space.wz + (w_oa - self.space.wz) * share
        return AirState(t, w, 420.0), 2000.0 * damper_fraction(pos), 0.0

    def _solve_exhaust(self) -> None:
        """
        Exhaust fan against the exhaust path (filter, wheel exhaust side, EA damper) with the
        space pressure behind it: the space pressure falls as the exhaust rises above the supply.
        """
        ef = self.return_fan
        De = ef.design_cfm
        k = (sum(s.k(De) for s in self.ex_k_secs) + sum(w.k_exhaust(De) for w in self.wheels)
             + self.exhaust_casing / De ** 2)
        c_b = float(self.space.spec.get("leak_c", 4000.0))     # building leakage, cfm at 1 in. w.c.
        Qs = self.duct.q_vav if self.duct else 0.0
        shared = self.shared_space_pressure()

        def p_b(Q: float) -> float:
            return shared if shared is not None else ssq((Qs - Q) / c_b)

        def resid(Q: float) -> float:
            return ef.pressure(Q) + p_b(Q) - k * ssq(Q)

        lo, hi = -0.5 * De, 2.5 * De
        r_lo = resid(lo)
        for _ in range(50):
            mid = (lo + hi) / 2.0
            r = resid(mid)
            if (r > 0) == (r_lo > 0):
                lo, r_lo = mid, r
            else:
                hi = mid
        Q = (lo + hi) / 2.0
        self.q_e = Q
        ef.q = Q
        self.p_b_own = 0.7 * self.p_b_own + 0.3 * p_b(Q)

    def shared_space_pressure(self):
        """The pressure of another unit's space this unit's exhaust draws from (space_of), or None."""
        return self.space_owner.space_pressure() if self.space_owner is not None else None

    # ------------------------------------------------------------- publish

    def _noise(self, sd: float) -> float:
        return self.rng.gauss(0.0, sd)

    def _ra(self) -> tuple:
        return self._ra_cache

    def _filter_dp(self, f: Filter) -> float:
        if f.path == "exhaust":
            return f.k(self.exhaust_design_cfm()) * self.q_e * self.q_e
        return f.k(self.p["design_cfm"]) * self.q_s * self.q_s

    def _publish(self) -> None:
        if not hasattr(self, "drives"):
            return
        s, pa = self.signals, psychro.p_atm(0)
        self._ra_cache = self.return_air()
        # sensors written into the controller (faults and noise applied), in name order
        sensors = [x for sec in self.supply + self.ret_path for x in sec.sensors()]
        for x in sorted(sensors, key=lambda x: x.name):
            s[x.name] = x.value(self)
        drives_txt = []
        for d, v in self.drives.items():
            s[f"{d}_amps"] = round(min(30.0, max(0.0, v.current + (self._noise(0.04) if v.modulating else 0.0))), 2)
            s[f"{d}_vfd_fb"] = round(v.role_out("speed_fb"), 1)
            s[f"{d}_vfd_flt"] = v.role_out("fault_out")
            s[f"{d}_freq"] = round(v.freq, 1)
            drives_txt.append(f"{d}|{v.status_line()}")
        s["drives"] = "\n".join(drives_txt)
        for sec in self.supply + self.ret_path + [self.space]:
            sec.publish(s)
        s["supply_cfm"] = round(self.q_s, 0)
        s["fan_lat"] = round(self.t_fan, 2)
        s["sa_temp_actual"] = round(self.t_sa, 2)
        s["sa_dewpoint"] = round(psychro.dewpoint(self.t_sa, self.w_sa, pa), 1)
        s["oat"] = round(self.p["oat"], 1)
        s["occupied"] = self._occ
        c = self.contacts()
        s["safety_chain_ok"] = bool(all(c[n] for n in self.safety_chain))
        s["sim_clock"] = self.clock().strftime("%a %Y-%m-%d %H:%M")
        if self.space_owner is not None:              # space_of: show the space this unit serves
            o = self.space_owner.signals
            for k in ("zone_temp", "zone_rh", "zone_co2"):
                s[k] = o.get(k, s[k])
        if hasattr(self, "_layout"):
            s["layout"] = self._layout

    def fault_text(self, code) -> str:
        first = next(iter(self.drives.values()), None)
        return getattr(type(first), "FAULT_TEXT", {}).get(code, "") if first is not None else ""


class AhuVavEcon(AirUnit):
    """AHU-1: VAV AHU with economizer, 4-fan supply array and return fan (ALC vav_ahu_econ)."""

    TYPE = "ahu_vav_econ"
    SPEC = AHU_VAV_ECON

    def reset(self) -> None:
        super().reset()
        by_tag = {c.tag: c.coil for c in self.coils}
        self.ph, self.cc, self.hc = by_tag["ph"], by_tag["cc"], by_tag["hc"]   # the plants' view (until step 3)


class Doas(AirUnit):
    """DOAS-1: 100 % outdoor air with an energy wheel (docs/AHU_SECTIONS_DESIGN.md, section 7)."""

    TYPE = "doas"
    KEY = (("sa_temp", "SAT", "°F", 1), ("supply_cfm", "", "cfm", 0), ("whl_rpm", "wheel", "rpm", 0),
           ("ph_lat", "PH LAT", "°F", 1))
    SPEC = DOAS
