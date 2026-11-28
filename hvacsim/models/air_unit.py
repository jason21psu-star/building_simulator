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
from .components.sections import (SECTION_TYPES, AirState, Duct, Fan, FanArray, Filter, Meta, MixingBox, Return,
                                   Space, Station, SteamHumidifierSection, WaterCoilSection)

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

PRESETS: Dict[str, Dict[str, Any]] = {"ahu_vav_econ": AHU_VAV_ECON}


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
    def space_extra_outflow(self) -> float:
        return 0.0

    def inlet_flow(self) -> float:
        return 0.0

    def inlet_streams(self) -> list:
        return []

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
        k_int = sum(f.k(D) for f in self.filters) + (self.casing_loss + sum(s.loss_in for s in self.supply)) / D ** 2 \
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
        for sec in self.supply_fans + self.return_fans:
            for d in sec.names:
                v = self.drives[d]
                v.powered = self.power_ok                     # ATS power (generator plant)
                v.wire(start=bool(self.inputs[f"{d}_ss"]), safeties=chain,
                       speed_ref=float(self.inputs[f"{d}_vfd_spd"]))
                v.step(h, sec.load_fn(d))

        # ---------------- actuators ----------------
        for sec in self.supply:
            sec.actuate(h)

        # ---------------- terminals, airflow ----------------
        self.duct.update_demand(h, now, self._occ)
        self._solve_supply()
        if self.mix is not None:
            self.mix.solve()
            if self.return_fan is not None:
                self.return_fan.q = self.mix.q_r
        Qs = self.q_s

        # ---------------- air conditions through the unit ----------------
        t_oa, w_oa = p["oat"], p["oa_w"]
        t_ra, w_ra, co2_ra = self.return_air()            # zones + plenum gain from lights
        a, q_coil, oa_frac = self.mix.mix(h, t_oa, w_oa, AirState(t_ra, w_ra), self.space.tz, self.space.wz,
                                          self.t_mix)
        self.t_mix = a.t
        t_pre_hum = None
        last_body = max(i for i, s in enumerate(self.supply) if not isinstance(s, (Station, Duct)))
        for i, sec in enumerate(self.supply):
            if sec is self.mix or isinstance(sec, Duct):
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
        co2_sa = self.mix.co2_mixed(co2_ra)
        self.space.step(h, self._occ, self.duct.q_vav, AirState(t5, w5), co2_sa, t_oa, w_oa,
                        max(0.0, -self.mix.q_ea), pa)
        self.co2_sa = co2_sa                              # simulated VAV zones receive this

    # ------------------------------------------------------------- publish

    def _noise(self, sd: float) -> float:
        return self.rng.gauss(0.0, sd)

    def _ra(self) -> tuple:
        return self._ra_cache

    def _filter_dp(self, f: Filter) -> float:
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
