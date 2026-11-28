"""
Air unit sections (docs/AHU_SECTIONS_DESIGN.md, section 2).

A section is one piece of an air unit's air path: it declares its hardware
points, faults and parameters, moves its actuators, contributes its share of
the pressure drop and transforms the air passing through it.  The unit
(models/air_unit.py) holds them in path order and runs them.

The physics is today's AHU's, moved here unchanged: actuators and valves
(airside.Actuator, equal_percentage), water coils (airside.WaterCoil), the
steam humidifier, the fan curves and their drives.

Every section is built from a spec dict (a row of the unit's section list):
    {type: water_coil, tag: cc, valve: clg_vlv, fault_prefix: clg, medium: chw, ...}
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from ... import psychro
from ..base import FaultDef, ParamInfo, SignalDef
from .airside import (AIR_LB_PER_CFM_H, SENSIBLE, Actuator, SteamHumidifier, WaterCoil, damper_fraction,
                      equal_percentage, signal_2_10, ssq, ssqrt)
from .drives import build_drive
from .water import WaterConnection

_A = "analog"
DRIVE_FAULTS = {
    "overcurrent_trip": "Drive overcurrent trip",
    "cooling_fan_failed": "Drive cooling fan failed",
    "coupling_failed": "Motor-fan coupling failed",
    "bearing_worn": "Worn fan bearings",
}
DRIVE_KEYS = ("hand", "off", "auto", "reset", "hand_ref")
SECTION_TYPES: Dict[str, type] = {}


def section_type(cls):
    SECTION_TYPES[cls.KIND] = cls
    return cls


class Meta:
    """What a unit's sections declare: model inputs, signals, faults, parameters, actions."""

    def __init__(self):
        self.inputs: List[SignalDef] = []
        self.signals: List[SignalDef] = []
        self.faults: List[FaultDef] = []
        self.defaults: Dict[str, Any] = {}
        self.param_info: Dict[str, ParamInfo] = {}
        self.conditions: List[str] = []
        self.actions: List[str] = []

    def ao(self, name: str, desc: str) -> None:
        self.inputs.append(SignalDef(name, _A, "percent", desc, 0.0))

    def bo(self, name: str, desc: str) -> None:
        self.inputs.append(SignalDef(name, "binary", description=desc, default=False))

    def sig(self, name: str, units: str, desc: str, kind: str = _A, default: Any = 0.0) -> None:
        if kind == "binary":
            self.signals.append(SignalDef(name, "binary", description=desc, default=default))
        else:
            self.signals.append(SignalDef(name, kind, units or "noUnits", desc, default))

    def fault(self, name: str, text: str, group: str, *extra) -> None:
        if any(f.name == name for f in self.faults):
            return                                   # shared by several sections (e.g. hw_plant_off)
        self.faults.append(FaultDef(name, text, group, *extra))

    def param(self, name: str, default: Any, info: Optional[ParamInfo] = None, condition: bool = False) -> None:
        self.defaults.setdefault(name, default)
        if info is not None:
            self.param_info[name] = info
        if condition and name not in self.conditions:
            self.conditions.append(name)


class AirState:
    """Air passing through the unit: temperature (°F), humidity ratio, CO2 (ppm)."""

    __slots__ = ("t", "w", "co2")

    def __init__(self, t: float, w: float, co2: float = 450.0):
        self.t, self.w, self.co2 = t, w, co2


class Section:
    KIND = ""

    def __init__(self, unit, spec: Dict[str, Any]):
        self.unit = unit
        self.spec = dict(spec)
        self.tag = str(spec.get("tag") or self.KIND)
        self.loss_in = float(spec.get("loss", 0.0))     # pressure drop at design airflow, in. w.c.

    # declared once, before the model exists
    def declare(self, m: Meta) -> None:
        pass

    def reset(self) -> None:
        pass

    def actuate(self, h: float) -> None:
        pass

    def air(self, h: float, a: AirState, q: float, q_coil: float, pa: float) -> AirState:
        return a

    def publish(self, s: Dict[str, Any]) -> None:
        pass

    def sensors(self) -> List["Sensor"]:
        return []

    def action(self, name: str, value: Any = None) -> bool:
        return False

    def page(self) -> Dict[str, Any]:
        """What the page renderer needs to draw this section (signal names, labels)."""
        return {"type": self.KIND, "tag": self.tag}

    # helpers
    @property
    def p(self) -> Dict[str, Any]:
        return self.unit.p

    def fault(self, name: str) -> bool:
        return self.unit.fault(name)

    def fault_value(self, name: str) -> float:
        return self.unit.fault_value(name)


# ----------------------------------------------------------------------------- sensors

class Sensor:
    """
    One hardware input the unit writes into its controller.  `read()` gives the true
    value; faults and noise follow today's AHU rules (a failed sensor reads its fault
    value and draws no noise).
    """

    def __init__(self, name: str, read, *, noise: float = 0.0, noise_param: Optional[str] = None,
                 digits: int = 2, offset_fault: Optional[str] = None, failed_fault: Optional[str] = None,
                 drift_fault: Optional[str] = None, zero_fault: Optional[str] = None, lo: Optional[float] = None,
                 hi: Optional[float] = None, reversed_fault: Optional[str] = None):
        self.name, self.read = name, read
        self.noise, self.noise_param, self.digits = noise, noise_param, digits
        self.offset_fault, self.failed_fault, self.drift_fault = offset_fault, failed_fault, drift_fault
        self.zero_fault, self.lo, self.hi, self.reversed_fault = zero_fault, lo, hi, reversed_fault

    def value(self, unit) -> float:
        f = unit.fault
        if self.failed_fault and f(self.failed_fault):
            return round(unit.fault_value(self.failed_fault), self.digits)
        if self.zero_fault and f(self.zero_fault):
            return round(0.0, self.digits)
        v = self.read()
        if self.reversed_fault and f(self.reversed_fault):
            v = -v
        sd = unit.p[self.noise_param] if self.noise_param else self.noise
        v = v + unit._noise(sd)
        if self.offset_fault and f(self.offset_fault):
            v += unit.fault_value(self.offset_fault)
        if self.drift_fault and f(self.drift_fault):
            v += unit.fault_value(self.drift_fault)
        if self.lo is not None:
            v = max(self.lo, v)
        if self.hi is not None:
            v = min(self.hi, v)
        return round(v, self.digits)


# ----------------------------------------------------------------------------- mixing box

@section_type
class MixingBox(Section):
    """
    OA / RA / EA dampers on one 2-10 V signal (OA and EA fail closed, RA fails open),
    and the return-side airflow solve: return fan, return duct, the three dampers and
    building leakage, giving return / OA / EA flow and the mixing plenum pressure.
    """

    KIND = "mixing_box"

    def declare(self, m: Meta) -> None:
        sig = self.spec.get("signal", "ma_dmpr")
        self.signal = sig
        m.ao(sig, f"{sig} signal, % of 10 V")
        for k, u, d in (("return_cfm", "cubicFeetPerMinute", "Return airflow"),
                        ("oa_cfm", "cubicFeetPerMinute", "Outdoor airflow"),
                        ("ea_cfm", "cubicFeetPerMinute", "Exhaust airflow"),
                        ("oa_fraction", "percent", "Outdoor air fraction"),
                        ("oa_dmpr_pos", "percent", "OA damper position"),
                        ("ra_dmpr_pos", "percent", "RA damper position"),
                        ("ea_dmpr_pos", "percent", "EA damper position"),
                        ("mixed_temp", "degreesFahrenheit", "True mixed air temp (before preheat)"),
                        ("mix_plenum_p", "inchesOfWater", "Mixing plenum static"),
                        ("return_plenum_p", "inchesOfWater", "Return plenum static"),
                        ("building_p", "inchesOfWater", "Building pressure")):
            m.sig(k, u, d)
        g = "Dampers"
        m.fault("oa_actuator_failed", "OA damper actuator failed (springs closed)", g)
        m.fault("ra_actuator_failed", "RA damper actuator failed (springs open)", g)
        m.fault("ea_actuator_failed", "EA damper actuator failed (springs closed)", g)
        m.fault("oa_damper_stuck", "OA damper stuck", g, "number", 20.0, "%", "Stuck position")
        m.fault("oa_linkage_slipped", "OA damper linkage slipped (half travel)", g)
        m.fault(f"{sig.split('_')[0]}_wire_broken", "Mixed air damper signal wire broken", g)
        self.wire_fault = f"{sig.split('_')[0]}_wire_broken"

    def reset(self) -> None:
        self.act = {"oa": Actuator(150.0, 0.0), "ra": Actuator(150.0, 0.0), "ea": Actuator(150.0, 0.0)}
        self.oa_pos, self.ra_pos, self.ea_pos = 0.0, 1.0, 0.0
        self.q_r = 0.0
        self.q_oa = self.q_ra = self.q_ea = 0.0
        self.p_mp = self.p_rp = 0.0
        self.p_b = 0.0
        self.t_mix = None

    def actuate(self, h: float) -> None:
        u = self.unit
        sig = 0.0 if u.fault(self.wire_fault) else float(u.inputs[self.signal])
        cmd = signal_2_10(sig)
        stuck_oa = u.fault_value("oa_damper_stuck") / 100.0 if u.fault("oa_damper_stuck") else None
        oa_act = self.act["oa"].step(h, cmd, not u.fault("oa_actuator_failed"), stuck_oa)
        self.oa_pos = oa_act * (0.5 if u.fault("oa_linkage_slipped") else 1.0)
        self.ra_pos = 1.0 - self.act["ra"].step(h, cmd, not u.fault("ra_actuator_failed"))
        self.ea_pos = self.act["ea"].step(h, cmd, not u.fault("ea_actuator_failed"))

    def suction(self) -> float:
        """Supply side: the fans draw from the mixing plenum (its suction, last solve)."""
        return max(0.0, -self.p_mp)

    def solve(self) -> None:
        """Return fan, dampers and building pressure for the current supply flow."""
        u = self.unit
        p = u.p
        rf = u.return_fan
        s_r = rf.drive.speed_pu if (rf is not None and not u.fault(f"{rf.tag}_coupling_failed")) else 0.0
        q_rd = float(rf.design_cfm) if rf is not None else p["design_cfm"]
        Qf_r, shut_r = 2.0 * q_rd, 2.4
        k_rd = 1.0 / q_rd ** 2
        c_oa = 43800.0 * damper_fraction(self.oa_pos)
        c_ra = 34800.0 * damper_fraction(self.ra_pos)
        c_ea = 36500.0 * damper_fraction(self.ea_pos)
        c_b = 9000.0
        Qs = u.q_s
        extra_out = u.space_extra_outflow()           # other units' exhaust from this space

        def resid(Qr: float) -> Tuple[float, tuple]:
            Qexf = Qs - Qr - extra_out
            Pb = ssq(Qexf / c_b)
            fan = shut_r * (s_r * s_r - ssq(Qr / Qf_r) / 1.0) if s_r > 0 else -shut_r * ssq(Qr / Qf_r)
            Prp = Pb - k_rd * ssq(Qr) + fan
            Qea = c_ea * ssqrt(Prp)
            Qra = Qr - Qea
            Pmp = Prp - ssq(Qra / c_ra)
            Qoa = c_oa * ssqrt(-Pmp)
            return Qoa + Qra + u.inlet_flow() - Qs, (Pb, Prp, Pmp, Qoa, Qra, Qea)

        lo, hi = -0.5 * Qs - 5000.0, Qs + 20000.0
        r_lo, _ = resid(lo)
        for _ in range(60):
            mid = (lo + hi) / 2.0
            r, _ = resid(mid)
            if (r > 0) == (r_lo > 0):
                lo, r_lo = mid, r
            else:
                hi = mid
        Qr = (lo + hi) / 2.0
        _, (Pb, Prp, Pmp, Qoa, Qra, Qea) = resid(Qr)
        self.q_r, self.p_b, self.p_rp = Qr, Pb, Prp
        self.p_mp = 0.7 * self.p_mp + 0.3 * Pmp       # relaxed: feeds back into the supply solve
        self.q_oa, self.q_ra, self.q_ea = Qoa, Qra, Qea

    def mix(self, h: float, t_oa: float, w_oa: float, ret: AirState, space_t: float, space_w: float,
            prev_t: float) -> Tuple[AirState, float, float]:
        """Mixed air and the airflow through the coils.  Returns (air, q_coil, outdoor air fraction)."""
        u = self.unit
        Qs = u.q_s
        qoa, qra = max(0.0, self.q_oa), max(0.0, self.q_ra)
        inlets = u.inlet_streams()                    # ducted inlets (DOAS air): [(cfm, AirState)]
        q_in = sum(q for q, _a in inlets)
        if Qs > 100.0 and qoa + qra + q_in > 1.0:
            if not inlets:
                t_mix = (qoa * t_oa + qra * ret.t) / (qoa + qra)
                w_mix = (qoa * w_oa + qra * ret.w) / (qoa + qra)
            else:
                tot = qoa + qra + q_in
                t_mix = (qoa * t_oa + qra * ret.t + sum(q * a.t for q, a in inlets)) / tot
                w_mix = (qoa * w_oa + qra * ret.w + sum(q * a.w for q, a in inlets)) / tot
            q_coil = Qs
        else:
            # fans off: wind/stack draft through the OA damper keeps pulling outdoor air into the
            # unit (that's how coils freeze when the OA damper doesn't close)
            share = min(1.0, damper_fraction(self.oa_pos) * 1.2)
            target = space_t + (t_oa - space_t) * share
            t_mix = prev_t + (target - prev_t) * min(1.0, h / 300.0)
            w_mix = space_w + (w_oa - space_w) * share
            q_coil = 2000.0 * damper_fraction(self.oa_pos)
        self.t_mix = t_mix
        return AirState(t_mix, w_mix), q_coil, (qoa / max(Qs, 1.0) if Qs > 100 else 0.0)

    def co2_mixed(self, co2_ra: float) -> float:
        qoa, qra = max(0.0, self.q_oa), max(0.0, self.q_ra)
        inlets = self.unit.inlet_streams()
        if self.unit.q_s > 100:
            if not inlets:
                return (qoa * 420.0 + qra * co2_ra) / max(qoa + qra, 1.0)
            q_in = sum(q for q, _a in inlets)
            return ((qoa * 420.0 + qra * co2_ra + sum(q * a.co2 for q, a in inlets))
                    / max(qoa + qra + q_in, 1.0))
        return co2_ra

    def page(self) -> Dict[str, Any]:
        return {"type": self.KIND, "tag": self.tag}

    def publish(self, s: Dict[str, Any]) -> None:
        Qs = self.unit.q_s
        s["return_cfm"] = round(self.q_r, 0)
        s["oa_cfm"] = round(self.q_oa, 0)
        s["ea_cfm"] = round(self.q_ea, 0)
        s["oa_fraction"] = round(100.0 * max(0.0, self.q_oa) / Qs, 1) if Qs > 100 else 0.0
        s["oa_dmpr_pos"] = round(100.0 * self.oa_pos, 1)
        s["ra_dmpr_pos"] = round(100.0 * self.ra_pos, 1)
        s["ea_dmpr_pos"] = round(100.0 * self.ea_pos, 1)
        s["mixed_temp"] = round(self.t_mix if self.t_mix is not None else self.unit.t_mix, 2)
        s["mix_plenum_p"] = round(self.p_mp, 3)
        s["return_plenum_p"] = round(self.p_rp, 3)
        s["building_p"] = round(self.p_b, 3)


# ----------------------------------------------------------------------------- filter

@section_type
class Filter(Section):
    """Filter bank with a DP transmitter: square-law loss growing with loading; blown filter."""

    KIND = "filter"

    def declare(self, m: Meta) -> None:
        t = self.tag
        self.dp_name = self.spec.get("dp", f"{t}_dp")
        self.clean_in = float(self.spec.get("clean_in", 0.35))
        self.loading_param = self.spec.get("loading_param", "filter_loading" if t == "pf" else f"{t}_loading")
        self.blown_fault = self.spec.get("blown_fault", "filter_blown" if t == "pf" else f"{t}_blown")
        self.reversed_fault = self.spec.get("reversed_fault", f"{t}_tubes_reversed")
        m.sig(self.dp_name, "inchesOfWater", self.spec.get("label", "Filter differential pressure"))
        m.sig(f"{self.dp_name}_actual", "inchesOfWater", f"True {self.spec.get('label', 'filter').lower()} dP")
        m.param(self.loading_param, float(self.spec.get("loading", 0.2)),
                ParamInfo("", f"{self.spec.get('name', 'Filter')} loading (0-1)", "Conditions", "", minimum=0,
                          maximum=1), condition=True)
        m.fault(self.blown_fault, f"{self.spec.get('name', 'Prefilter')} blown out", "Filter")
        m.fault(self.reversed_fault, f"{self.spec.get('name', 'Filter')} dP tubes reversed", "Sensors")

    def k(self, design_cfm: float) -> float:
        if self.fault(self.blown_fault):
            return 0.05 / design_cfm ** 2
        return self.clean_in * (1.0 + 2.0 * self.p[self.loading_param]) / design_cfm ** 2

    def dp(self, q: float, design_cfm: float) -> float:
        return self.k(design_cfm) * q * q

    path = "supply"                                  # set by the unit: supply or exhaust (its airflow)

    def sensors(self) -> List[Sensor]:
        return [Sensor(self.dp_name, lambda: self.unit._filter_dp(self), noise=0.003, digits=3,
                       reversed_fault=self.reversed_fault)]

    def page(self) -> Dict[str, Any]:
        return {"type": self.KIND, "tag": self.tag, "label": self.spec.get("short", self.tag.upper()), "dp": self.dp_name}

    def publish(self, s: Dict[str, Any]) -> None:
        s[f"{self.dp_name}_actual"] = round(self.unit._filter_dp(self), 3)


# ----------------------------------------------------------------------------- water coil

@section_type
class WaterCoilSection(Section):
    """
    A water coil with its 2-way valve (2-10 V, spring-return fail position) and its water
    connection (medium chw or hw).  Signals and faults keep today's AHU names:
    valve point `valve` (e.g. clg_vlv), coil truths `tag` (e.g. cc_lat), faults `fault_prefix`.
    """

    KIND = "water_coil"

    def declare(self, m: Meta) -> None:
        t, sp = self.tag, self.spec
        self.valve = sp.get("valve", f"{t}_vlv")
        self.fp = sp.get("fault_prefix", t)
        self.medium = sp.get("medium", "hw")
        self.cooling = self.medium == "chw"
        self.fail_open = str(sp.get("fail", "closed")).lower() == "open"
        self.name = sp.get("name", {"chw": "Cooling coil", "hw": "Heating coil"}[self.medium])
        m.ao(self.valve, f"{self.valve} signal, % of 10 V")
        m.sig(f"{self.valve}_pos", "percent", f"{self.name} valve position")
        m.sig(f"{t}_lat", "degreesFahrenheit", f"{self.name} leaving air")
        m.sig(f"{t}_lwt", "degreesFahrenheit", f"{self.name} water temp")
        m.sig(f"{t}_gpm", "usGallonsPerMinute", f"{self.name} flow")
        if self.cooling:
            m.sig(f"{t}_tons", "tonsRefrigeration", f"{self.name} load")
        else:
            m.sig(f"{t}_mbh", "noUnits", f"{self.name} load, MBH")
        m.sig(f"{t}_frozen", "", f"{self.name} frozen / damaged", "binary", False)
        g = sp.get("group", self.name)
        m.fault(f"{self.fp}_valve_stuck", f"{sp.get('label', self.name.split()[0])} valve stuck", g, "number", 0.0,
                "%", "Stuck position")
        fail_txt = "springs OPEN" if self.fail_open else "springs closed"
        m.fault(f"{self.fp}_actuator_failed", f"{sp.get('label', self.name.split()[0])} actuator failed ({fail_txt})", g)
        self.wire_fault = f"{self.fp}_wire_broken" if sp.get("wire_fault") else None
        if self.wire_fault:
            m.fault(self.wire_fault, f"{sp.get('label', self.name.split()[0])} signal wire broken", g)
        # water supply (until the connection system; the unit's plant parameters)
        if self.cooling:
            m.fault("chw_plant_off", "Chilled water plant off (no flow)", "Plant")
            m.fault("chw_warm", "Warm chilled water", "Plant", "number", 55.0, "°F", "CHW supply temperature")
        else:
            m.fault("hw_plant_off", "Hot water plant off (no flow)", "Plant")
        if self.cooling:
            m.param("chw_supply_temp", 44.0, ParamInfo("", "CHW supply", "Conditions", "°F", minimum=30, maximum=80),
                    condition=True)
            m.param("loop_dp_pct", 100.0, ParamInfo("", "Loop dP", "Conditions", "%", minimum=0, maximum=200),
                    condition=True)
        else:
            m.param("hw_supply_temp", 140.0, ParamInfo("", "HW supply", "Conditions", "°F", minimum=40, maximum=250),
                    condition=True)
            m.param("hw_dp_pct", 100.0, ParamInfo("", "HW loop dP", "Conditions", "%", minimum=0, maximum=200),
                    condition=True)

    def reset(self) -> None:
        sp = self.spec
        D = self.unit.p["design_cfm"]
        self.act = Actuator(float(sp.get("stroke_s", 90.0)), 1.0 if self.fail_open else 0.0)
        self.coil = WaterCoil(cfm_d=D * float(sp.get("cfm_share", 1.0)), gpm_d=float(sp["gpm"]),
                              ewt_d=float(sp["ewt"]), eat_d=float(sp["eat"]), lat_d=float(sp["lat"]),
                              ew_d=float(sp.get("ew", 0.0)), capacitance=float(sp.get("capacitance", 300.0)),
                              cooling=self.cooling)
        self.coil.lwt = self.unit.p.get("initial_zone_temp", 72.0)   # water in the coil starts at room temperature
        self.pos = 0.0
        self.lat = self.coil.lwt
        if not hasattr(self, "conn"):
            self.conn = WaterConnection(
                self.unit, self.medium, f"{self.tag} ({self.name.lower()})", design_gpm=lambda: self.coil.gpm_d,
                flow=lambda: self.coil.flow_gpm, return_t=self._return_t, load_btuh=lambda: self.coil.q,
                apply=self._apply, plant=sp.get("from"), branch=sp.get("branch"))

    def _return_t(self) -> float:
        """Water leaving the coil; a coil with (almost) no flow returns the supply temperature (HW)."""
        if self.cooling or self.coil.flow_gpm > 0.01:
            return self.coil.lwt
        return self.conn.supply_t if self.conn.supply_t is not None else self.p["hw_supply_temp"]

    def _apply(self, t: float, dp_pct: float) -> None:
        """A plant's branch supply: also shown as the unit's plant conditions."""
        if self.cooling:
            self.p["chw_supply_temp"], self.p["loop_dp_pct"] = t, dp_pct
        else:
            self.p["hw_supply_temp"], self.p["hw_dp_pct"] = t, dp_pct

    def actuate(self, h: float) -> None:
        u = self.unit
        sig = 0.0 if (self.wire_fault and u.fault(self.wire_fault)) else float(u.inputs[self.valve])
        stuck = (u.fault_value(f"{self.fp}_valve_stuck") / 100.0) if u.fault(f"{self.fp}_valve_stuck") else None
        self.pos = self.act.step(h, signal_2_10(sig), not u.fault(f"{self.fp}_actuator_failed"), stuck)

    def supply(self) -> Tuple[float, float]:
        """(entering water temperature, flow factor) from the coil's water supply."""
        u, p = self.unit, self.unit.p
        conn = getattr(self, "conn", None)
        fed = conn is not None and conn.supply_t is not None          # a plant feeds this coil
        if self.cooling:
            supply = conn.supply_t if fed else p["chw_supply_temp"]
            dp = conn.dp_pct if fed else p["loop_dp_pct"]
            if u.fault("chw_plant_off"):
                return supply, 0.0
            t = u.fault_value("chw_warm") if u.fault("chw_warm") else supply
            return t, math.sqrt(max(0.0, dp) / 100.0)
        supply = conn.supply_t if fed else p["hw_supply_temp"]
        dp = conn.dp_pct if fed else p["hw_dp_pct"]
        if u.fault("hw_plant_off"):
            return supply, 0.0
        return supply, math.sqrt(max(0.0, dp) / 100.0)

    def air(self, h: float, a: AirState, q: float, q_coil: float, pa: float) -> AirState:
        ewt, fac = self.supply()
        gpm = self.coil.gpm_d * equal_percentage(self.pos) * fac if fac > 0 else 0.0
        t, w = self.coil.step(h, q_coil, a.t, a.w, ewt, gpm, pa)
        self.lat = t
        return AirState(t, w, a.co2)

    def page(self) -> Dict[str, Any]:
        t = self.tag
        return {"type": self.KIND, "tag": t, "label": self.spec.get("short", self.medium.upper()), "name": self.name,
                "pos": f"{self.valve}_pos", "lat": f"{t}_lat", "lwt": f"{t}_lwt", "gpm": f"{t}_gpm",
                "frozen": f"{t}_frozen", "load": f"{t}_tons" if self.cooling else f"{t}_mbh",
                "load_units": "tons" if self.cooling else "MBH"}

    def publish(self, s: Dict[str, Any]) -> None:
        c, t = self.coil, self.tag
        s[f"{self.valve}_pos"] = round(100.0 * self.pos, 1)
        s[f"{t}_lat"] = round(self.lat, 2)
        s[f"{t}_lwt"] = round(c.lwt, 1)
        s[f"{t}_gpm"] = round(c.flow_gpm, 1)
        if self.cooling:
            s[f"{t}_tons"] = round(max(0.0, -c.q) / 12000.0, 1)
        else:
            s[f"{t}_mbh"] = round(max(0.0, c.q) / 1000.0, 1)
        s[f"{t}_frozen"] = c.frozen or c.damaged


# ----------------------------------------------------------------------------- humidifier

@section_type
class SteamHumidifierSection(Section):
    """Steam grid: enable relay + 2-10 V valve (fails closed), powered through the hardwired
    high-limit humidistat (auto reset, 5 % RH differential)."""

    KIND = "steam_humidifier"

    def declare(self, m: Meta) -> None:
        sp = self.spec
        self.enable = sp.get("enable", "hum_enable")
        self.valve = sp.get("valve", "hum_vlv")
        m.ao(self.valve, f"{self.valve} signal, % of 10 V")
        m.bo(self.enable, f"{self.enable} relay")
        m.sig(f"{self.valve}_pos", "percent", "Humidifier valve position")
        m.sig("steam_lb_h", "poundsMassPerHour", "Steam injected")
        m.sig("hum_hl_tripped", "", "Humidifier high limit tripped", "binary", False)
        m.sig("duct_wetting", "", "Steam not absorbed (wet duct)", "binary", False)
        m.param("hum_high_limit", float(sp.get("high_limit", 75.0)))
        m.param("hum_capacity", float(sp.get("capacity", 250.0)))
        g = "Humidifier"
        m.fault("steam_off", "No steam", g)
        m.fault("hum_valve_stuck_open", "Steam valve stuck open", g)
        m.fault("hum_hl_failed", "High-limit humidistat failed (never trips)", g)
        m.fault("hum_hl_drift", "High-limit humidistat drifted", g, "number", 15.0, "%RH", "Offset")

    def reset(self) -> None:
        self.act = Actuator(60.0, 0.0)
        self.hum = SteamHumidifier(self.p["hum_capacity"])
        self.hl_tripped = False
        self.pos = 0.0

    def actuate(self, h: float) -> None:
        u = self.unit
        powered = bool(u.inputs[self.enable]) and not self.hl_tripped
        self.pos = self.act.step(h, signal_2_10(float(u.inputs[self.valve])), powered,
                                 1.0 if u.fault("hum_valve_stuck_open") else None)

    def air(self, h: float, a: AirState, q: float, q_coil: float, pa: float) -> AirState:
        t, w = self.hum.step(q, a.t, a.w, self.pos, not self.unit.fault("steam_off"), pa)
        return AirState(t, w, a.co2)

    def detect(self, rh_sa: float) -> None:
        u = self.unit
        sp = u.p["hum_high_limit"] + (u.fault_value("hum_hl_drift") if u.fault("hum_hl_drift") else 0.0)
        if u.fault("hum_hl_failed"):
            self.hl_tripped = False
        elif rh_sa > sp:
            self.hl_tripped = True
        elif rh_sa < sp - 5.0:
            self.hl_tripped = False

    def page(self) -> Dict[str, Any]:
        return {"type": self.KIND, "tag": self.tag, "label": self.spec.get("short", "HUM"), "pos": f"{self.valve}_pos"}

    def publish(self, s: Dict[str, Any]) -> None:
        s[f"{self.valve}_pos"] = round(100.0 * self.pos, 1)
        s["steam_lb_h"] = round(self.hum.steam, 1)
        s["hum_hl_tripped"] = self.hl_tripped
        s["duct_wetting"] = self.hum.wetting


# ----------------------------------------------------------------------------- fans

class _FanBase(Section):
    """Fans on hardwired drives (BO start, AO 0-10 V speed, safety chain, fault relay, AO1 feedback, CT)."""

    DRIVE_COMMON = {"min_hz": 12.0, "accel_s": 30.0, "decel_s": 30.0}

    def _declare_drive(self, m: Meta, d: str, label: str) -> None:
        m.ao(f"{d}_vfd_spd", f"{d}_vfd_spd signal, % of 10 V")
        m.bo(f"{d}_ss", f"{d}_ss relay")
        m.sig(f"{d}_amps", "amperes", f"{label} CT amps (0-30 A)")
        m.sig(f"{d}_vfd_fb", "percent", f"{label} VFD feedback (AO1, % of 10 V)")
        m.sig(f"{d}_vfd_flt", "", f"{label} VFD fault (RO3 closed = healthy)", "binary", True)
        m.sig(f"{d}_freq", "hertz", f"{label} output frequency")
        for k, txt in DRIVE_FAULTS.items():
            m.fault(f"{d}_{k}", f"{label}: {txt}", f"{label} drive")
        m.actions += [f"{d}.{k}" for k in DRIVE_KEYS]

    def _build_drive(self, d: str, motor: Dict[str, Any]) -> Any:
        u = self.unit
        u.inject[d] = set()
        v = build_drive(u.p[self.model_param], {**self.DRIVE_COMMON, **motor}, "hardwired", u.p[self.override_param],
                        u.inject[d])
        u.drive_p[d] = v.p
        u.drives[d] = v
        u.drive_labels[d] = self.labels[d]
        return v

    @staticmethod
    def load(k_design: float, flow: float, free_cfm: float, speed_pu: float, faults, d: str):
        """Fan load on its drive: torque ≈ k·s²·(0.4 + 1.2·φ), φ the flow coefficient."""
        k = k_design * (1.25 if faults(f"{d}_bearing_worn") else 1.0)
        if faults(f"{d}_coupling_failed"):
            return lambda s: 0.03 * s
        phi = flow / max(1.0, free_cfm * max(speed_pu, 0.05))
        return lambda s: k * s * s * (0.4 + 1.2 * max(0.0, min(1.0, phi)))


@section_type
class FanArray(_FanBase):
    """
    N direct-drive plenum fans into a common plenum, each on its own drive, each with a
    barometric backdraft damper.  Fan curve P = 6.0·(s² − (Q / 2·Qd)²) in. w.c.
    """

    KIND = "fan_array"

    def declare(self, m: Meta) -> None:
        sp = self.spec
        t = self.tag
        n = int(sp.get("fans", 4))
        self.names = [f"{t}{i}" for i in range(1, n + 1)]
        self.labels = {d: f"{t.upper()}-{i}" for i, d in enumerate(self.names, 1)}
        self.model_param = sp.get("model_param", "fan_drive_model")
        self.override_param = sp.get("override_param", f"{t}_drive")
        self.cfm_param = sp.get("cfm_param", "fan_design_cfm")
        m.param(self.model_param, str(sp.get("drive_model", "ach580")))
        m.param(self.override_param, {})
        m.param(self.cfm_param, float(sp.get("fan_cfm", 8000.0)))
        for d in self.names:
            self._declare_drive(m, d, self.labels[d])
        for d in self.names:
            m.sig(f"{d}_cfm", "cubicFeetPerMinute", f"{self.labels[d]} airflow")
        for d in self.names:
            m.sig(f"{d}_bd_pos", "percent", f"{self.labels[d]} barometric damper")
        for d in self.names:
            m.fault(f"{d}_bd_stuck_open", f"{self.labels[d]} barometric damper stuck open", "Fan array")
        for d in self.names:
            m.fault(f"{d}_bd_stuck_closed", f"{self.labels[d]} barometric damper stuck closed", "Fan array")

    def reset(self) -> None:
        motor = dict(self.spec.get("motor") or {"motor_amps": 14.0, "motor_kw": 7.5, "max_amps": 19.6, "inertia_h": 5.0})
        self.drives = {d: self._build_drive(d, motor) for d in self.names}
        self.q = {d: 0.0 for d in self.names}

    def fan_flow(self, d: str, P: float, speed: float) -> float:
        """Fan d flow (cfm) at plenum pressure rise P, including its barometric damper."""
        u = self.unit
        Qf = 2.0 * u.p[self.cfm_param]                 # free delivery at full speed
        shut = 6.0                                      # in. w.c. shutoff at full speed
        if u.fault(f"{d}_coupling_failed"):
            speed = 0.0
        fan_p = shut * speed * speed
        if u.fault(f"{d}_bd_stuck_closed"):
            return 0.0
        if P < fan_p:
            return Qf * math.sqrt(max(0.0, speed * speed - P / shut))
        if u.fault(f"{d}_bd_stuck_open"):
            return -1900.0 * math.sqrt(P - fan_p)      # backflow through the idle / weak fan
        return 0.0

    def max_pressure(self) -> float:
        return max([6.0 * self.drives[d].speed_pu ** 2 for d in self.names] + [0.0])

    def flow_at(self, P: float, speeds: Dict[str, float]) -> float:
        return sum(self.fan_flow(d, P, speeds[d]) for d in self.names)

    def record(self, P: float, speeds: Dict[str, float], flowing: bool) -> None:
        for d in self.names:
            self.q[d] = self.fan_flow(d, P, speeds[d]) if flowing else 0.0

    def load_fn(self, d: str):
        u = self.unit
        return self.load(0.87, self.q[d], 2.0 * u.p[self.cfm_param], self.drives[d].speed_pu, u.fault, d)

    def heat_kw(self) -> float:
        return sum(max(0.0, self.drives[d].power_kw) for d in self.names)

    def page(self) -> Dict[str, Any]:
        return {"type": self.KIND, "tag": self.tag, "fans": self.names, "labels": self.labels}

    def publish(self, s: Dict[str, Any]) -> None:
        p = self.unit.p
        for d in self.names:
            s[f"{d}_cfm"] = round(self.q[d], 0)
            q = self.q[d]
            if self.unit.fault(f"{d}_bd_stuck_open"):
                pos = 100.0
            elif self.unit.fault(f"{d}_bd_stuck_closed"):
                pos = 0.0
            else:
                pos = min(100.0, max(0.0, q / p[self.cfm_param] * 100.0))
            s[f"{d}_bd_pos"] = round(pos, 0)


@section_type
class Fan(_FanBase):
    """One fan on one drive (return, exhaust or a single supply fan)."""

    KIND = "fan"

    def declare(self, m: Meta) -> None:
        sp = self.spec
        t = self.tag
        self.names = [t]
        self.labels = {t: sp.get("label", t.upper())}
        self.model_param = sp.get("model_param", "fan_drive_model")
        self.override_param = sp.get("override_param", f"{t}_drive")
        self.cfm_param = sp.get("cfm_param", f"{t}_design_cfm")
        self.shutoff = float(sp.get("shutoff_in", 2.4))
        self.k_load = float(sp.get("k_load", 0.69))
        m.param(self.model_param, str(sp.get("drive_model", "ach580")))
        m.param(self.override_param, {})
        m.param(self.cfm_param, float(sp.get("cfm", 22000.0)))
        self._declare_drive(m, t, self.labels[t])
        self.flow_signal = sp.get("flow_signal")
        if self.flow_signal:
            m.sig(self.flow_signal, "cubicFeetPerMinute", f"{self.labels[t]} airflow")

    def reset(self) -> None:
        motor = dict(self.spec.get("motor") or {"motor_amps": 21.0, "motor_kw": 11.2, "max_amps": 29.4, "inertia_h": 6.0})
        self.drive = self._build_drive(self.tag, motor)
        self.drives = {self.tag: self.drive}
        self.q = 0.0

    @property
    def design_cfm(self) -> float:
        return self.unit.p[self.cfm_param]

    def speed(self) -> float:
        return self.drive.speed_pu if not self.unit.fault(f"{self.tag}_coupling_failed") else 0.0

    def pressure(self, Q: float) -> float:
        """Fan pressure rise at flow Q (negative: a stopped fan resists flow)."""
        s = self.speed()
        Qf = 2.0 * self.design_cfm
        return self.shutoff * (s * s - ssq(Q / Qf)) if s > 0 else -self.shutoff * ssq(Q / Qf)

    def max_pressure(self) -> float:
        return self.shutoff * self.speed() ** 2

    def flow_at(self, P: float, speeds: Optional[Dict[str, float]] = None) -> float:
        """Flow delivered against a pressure rise P (a supply fan; 0 when it can't overcome P)."""
        s = self.speed()
        if P >= self.shutoff * s * s:
            return 0.0
        return 2.0 * self.design_cfm * (max(0.0, s * s - P / self.shutoff)) ** 0.5

    def record(self, P: float, speeds: Dict[str, float], flowing: bool) -> None:
        self.q = self.flow_at(P) if flowing else 0.0

    def load_fn(self, d: str):
        u = self.unit
        k = self.k_load * (1.25 if u.fault(f"{d}_bearing_worn") else 1.0)
        if u.fault(f"{d}_coupling_failed"):
            return lambda s: 0.03 * s
        q_ratio = self.q / max(1.0, 2.0 * self.design_cfm * max(self.drive.speed_pu, 0.05))
        return lambda s: k * s * s * (0.4 + 1.2 * max(0.0, min(1.0, q_ratio)))

    def heat_kw(self) -> float:
        return max(0.0, self.drive.power_kw)

    def page(self) -> Dict[str, Any]:
        return {"type": self.KIND, "tag": self.tag, "label": self.labels[self.tag], "flow": self.flow_signal}

    def publish(self, s: Dict[str, Any]) -> None:
        if self.flow_signal:
            s[self.flow_signal] = round(self.q, 0)


# ----------------------------------------------------------------------------- sensor stations

@section_type
class Station(Section):
    """
    Sensors mounted between two sections: they read the air leaving the section before.
    Kinds: temp (point or averaging), rh, smoke (contact), freezestat (averaging element
    reading the coldest spot, manual reset).
    """

    KIND = "station"

    def declare(self, m: Meta) -> None:
        self.items = [x if isinstance(x, dict) else {"name": x} for x in self.spec.get("sensors", [])]
        for x in self.items:
            n, kind = x["name"], x.get("kind") or self._kind(x["name"])
            x["kind"] = kind
            if kind in ("temp", "averaging"):
                m.sig(n, "degreesFahrenheit", x.get("label", "Air temp"))
                if x.get("offset_fault"):
                    m.fault(x["offset_fault"], x.get("offset_text", f"{n} sensor offset"), "Sensors", "number",
                            float(x.get("offset", 4.0)), "°F")
            elif kind == "rh":
                m.sig(n, "percentRelativeHumidity", x.get("label", "Air humidity"))
                if x.get("failed_fault"):
                    m.fault(x["failed_fault"], x.get("failed_text", f"{n} sensor failed"), "Sensors", "number", 0.0,
                            "%RH")
            elif kind == "smoke":
                m.sig(n, "", x.get("label", "Smoke detector contact (closed = normal)"), "binary", True)
                m.fault(x["alarm_fault"], x.get("alarm_text", f"{n} smoke detector in alarm"), "Safeties")
            elif kind == "freezestat":
                m.sig(n, "", "Freezestat contact (closed = normal)", "binary", True)
                m.sig("coldest_temp", "degreesFahrenheit", "Coldest spot at the freezestat")
                m.sig("frz_tripped", "", "Freezestat tripped (latched)", "binary", False)
                m.param("freezestat_setpoint", float(x.get("setpoint", 38.0)))
                m.param("stratification", float(x.get("stratification", 0.25)))
                m.fault("frz_trip", "Freezestat tripped (forced)", "Safeties")
                m.fault("frz_failed", "Freezestat failed (never trips)", "Safeties")
                m.fault("poor_mixing", "Poor mixing (stratification)", "Safeties")
                m.actions.append(x.get("reset_action", "frz_reset"))

    @staticmethod
    def _kind(name: str) -> str:
        return "rh" if name.endswith("_rh") else "smoke" if name.endswith("smoke") else "temp"

    def reset(self) -> None:
        self.air_in = AirState(self.p.get("initial_zone_temp", 72.0), 0.0)
        self.t_cold = self.air_in.t
        self.frz_latched = False

    def air(self, h: float, a: AirState, q: float, q_coil: float, pa: float) -> AirState:
        self.air_in = a
        return a

    def freezestat(self) -> Optional[Dict[str, Any]]:
        return next((x for x in self.items if x["kind"] == "freezestat"), None)

    def cold_spot(self, t_mix: float, t_oa: float, oa_frac: float) -> None:
        """Coldest spot at the averaging element: unmixed outdoor air streaks through."""
        strat = 0.6 if self.fault("poor_mixing") else self.p["stratification"]
        self.t_cold = self.air_in.t - strat * max(0.0, t_mix - t_oa) * min(1.0, oa_frac * 2.0)
        if not self.fault("frz_failed") and self.t_cold < self.p["freezestat_setpoint"]:
            self.frz_latched = True

    def frz_ok(self) -> bool:
        return not (self.frz_latched or self.fault("frz_trip"))

    def contacts(self) -> Dict[str, bool]:
        out = {}
        for x in self.items:
            if x["kind"] == "freezestat":
                out[x["name"]] = self.frz_ok()
            elif x["kind"] == "smoke":
                out[x["name"]] = not self.fault(x["alarm_fault"])
        return out

    def action(self, name: str, value: Any = None) -> bool:
        x = self.freezestat()
        if x is None or name != x.get("reset_action", "frz_reset"):
            return False
        if self.t_cold > self.p["freezestat_setpoint"] + 2.0 and not self.fault("frz_trip"):
            self.frz_latched = False
            return True
        raise ValueError("freezestat is still cold - it won't reset")

    def sensors(self) -> List[Sensor]:
        out = []
        pa = psychro.p_atm(0)
        for x in self.items:
            n, k = x["name"], x["kind"]
            if k in ("temp", "averaging"):
                out.append(Sensor(n, lambda: self.air_in.t, noise_param="sensor_noise", digits=2,
                                  offset_fault=x.get("offset_fault")))
            elif k == "rh":
                out.append(Sensor(n, lambda: psychro.rh_from_w(self.air_in.t, self.air_in.w, pa), noise=0.3,
                                  digits=1, failed_fault=x.get("failed_fault"), hi=100.0))
        return out

    def page(self) -> Dict[str, Any]:
        temps = [x["name"] for x in self.items if x["kind"] in ("temp", "averaging")]
        return {"type": self.KIND, "label": self.spec.get("label", " / ".join(n.split("_")[0].upper() for n in temps)),
                "sensors": [{"name": x["name"], "kind": x["kind"]} for x in self.items]}

    def publish(self, s: Dict[str, Any]) -> None:
        s.update(self.contacts())
        if self.freezestat() is not None:
            s["coldest_temp"] = round(self.t_cold, 1)
            s["frz_tripped"] = self.frz_latched or self.fault("frz_trip")


# ----------------------------------------------------------------------------- duct and terminals

@section_type
class Duct(Section):
    """
    Supply duct: loss to the static sensor, high static switch at the fan discharge
    (manual reset), duct static sensor, and the terminals at the end:
    simulated VAV boxes (served_by) plus an aggregate of the rest of the boxes.
    """

    KIND = "duct"

    def declare(self, m: Meta) -> None:
        sp = self.spec
        self.static_name = (sp.get("static_sensor") or {}).get("name", "sa_static")
        self.terminal = str(sp.get("terminals", "vav"))
        self.flow_sensor = sp.get("flow_sensor")
        self.duct_loss_in = float(sp.get("loss_to_sensor", 1.0))
        m.sig(self.static_name, "inchesOfWater", "Supply duct static pressure")
        m.sig("fan_dp", "inchesOfWater", "Supply fan total pressure")
        m.sig(f"{self.static_name}_actual", "inchesOfWater", "True duct static at sensor")
        m.fault("static_tube_off", "Static pressure tube disconnected (reads 0)", "Sensors")
        m.fault("duct_leak", "Duct leak upstream of the static sensor", "Duct")
        if self.flow_sensor:
            m.sig(self.flow_sensor, "cubicFeetPerMinute", "Supply airflow station")
            m.fault(f"{self.flow_sensor}_failed", "Airflow station failed (reads 0)", "Sensors")
        hs = sp.get("high_static")
        self.hs_name = (hs or {}).get("name") if hs else None
        self.hs_action = None
        if self.terminal != "vav":
            # a fixed outlet: design airflow at outlet_in. w.c. (a DOAS into the space)
            m.param(f"{self.tag}_outlet_in", float(sp.get("outlet_in", 0.5)))
            if hs:
                self._declare_hs(m, hs)
            return
        self._declare_hs(m, hs or {})
        self._declare_vav(m, sp)

    def _declare_hs(self, m: Meta, hs: Dict[str, Any]) -> None:
        self.hs_name = hs.get("name", "hi_static")
        m.sig(self.hs_name, "", "High static switch contact (closed = normal)", "binary", True)
        m.sig("hs_tripped", "", "High static tripped (latched)", "binary", False)
        m.param("high_static_setpoint", float(hs.get("setpoint", 4.0)))
        m.fault("hs_failed", "High static switch failed (never trips)", "Safeties")
        self.hs_action = hs.get("reset_action", "hs_reset")
        m.actions.append(self.hs_action)

    def _declare_vav(self, m: Meta, sp: Dict[str, Any]) -> None:
        m.sig("discharge_static", "inchesOfWater", "Fan discharge static (high-static switch)")
        m.sig("vav_demand_cfm", "cubicFeetPerMinute", "Aggregate VAV airflow demand (boxes not simulated)")
        m.sig("vav_open_pct", "percent", "Aggregate VAV damper opening")
        m.sig("boxes_cfm", "cubicFeetPerMinute", "Airflow through simulated VAV boxes")
        m.sig("boxes", "noUnits", "Simulated VAV boxes served")
        m.sig("starved", "", "VAV boxes starved (static too low)", "binary", False)
        m.param("vav_min_static", float(sp.get("vav_min_static", 0.75)))
        m.param("occ_demand", 70.0)
        m.param("occ_peak", 15.0)
        m.param("unocc_demand", 25.0)
        m.param("demand_override", -1.0, ParamInfo("", "VAV demand (-1 = schedule)", "Conditions", "%", minimum=-1,
                                                   maximum=110), condition=True)
        m.fault("fire_damper_closed", "Fire damper closed in the duct", "Duct")

    def reset(self) -> None:
        D = self.p["design_cfm"]
        vav_static = self.p["vav_min_static"] if self.terminal == "vav" else self.p[f"{self.tag}_outlet_in"]
        self.c_open = D / math.sqrt(vav_static)
        self.c_vav = self.c_open
        self.q_vav = 0.0
        self.q_boxes = 0.0
        self.p_sp = 0.0
        self.p_dis = 0.0
        self.demand = 0.0
        self.hs_latched = False

    def k(self, design_cfm: float) -> float:
        return self.duct_loss_in / design_cfm ** 2

    def update_demand(self, h: float, now, occ: bool) -> None:
        """Aggregate VAV boxes: demand by schedule; pressure-independent conductance over ~15 s."""
        if self.terminal != "vav":
            return
        p = self.p
        if p["demand_override"] >= 0:
            demand_pct = p["demand_override"]
        elif occ:
            hour = now.hour + now.minute / 60.0
            demand_pct = p["occ_demand"] + p["occ_peak"] * max(0.0, math.cos((hour - 14.0) / 8.0 * math.pi))
        else:
            demand_pct = p["unocc_demand"]
        share = self.unit.aggregate_share()
        self.demand = p["design_cfm"] * share * demand_pct / 100.0
        c_open = self.c_open * share
        c_target = self.demand / math.sqrt(max(self.p_sp, 0.02))
        c_target = max(0.05 * c_open, min(c_open, c_target))
        self.c_vav += (c_target - self.c_vav) * min(1.0, h / 15.0)    # boxes re-position over ~15 s

    def terminals(self, q_prev: float, k_duct: float):
        """flows(psp) for the duct's terminals, and a finisher that records their flows."""
        u = self.unit
        if self.terminal != "vav":
            return self._outlet_terminals()
        fire = 0.05 if self.fault("fire_damper_closed") else 1.0
        c_agg = self.c_vav * fire
        c_leak = 4000.0 if self.fault("duct_leak") else 0.0
        boxes = u.boxes
        duct_loss_prev = k_duct * q_prev * q_prev

        def box_inlet(b, psp: float) -> float:
            x = b.p["duct_position"]
            if x < 0.75:                                  # upstream of the sensor: part of the duct loss still ahead
                return psp + (0.75 - x) / 0.75 * duct_loss_prev
            return psp * b.inlet_factor()

        def flows(psp: float) -> float:
            if psp <= 0:
                return 0.0
            q = (c_agg + c_leak) * math.sqrt(psp)
            for b in boxes:
                q += fire * b.flow_at(box_inlet(b, psp))
            return q

        def finish(psp: float, Q: float) -> None:
            self.q_vav = c_agg * math.sqrt(psp) if psp > 0 else 0.0
            self.q_boxes = 0.0
            for b in boxes:
                pin = box_inlet(b, psp) if Q > 0 else 0.0
                b._p_in_from_ahu = pin
                b._q_from_ahu = fire * b.flow_at(pin)
                self.q_boxes += b._q_from_ahu

        return flows, finish

    def _outlet_terminals(self):
        """A fixed outlet into a space (at its pressure), or another unit's ducted inlet (oa_from)."""
        u = self.unit
        c_leak = 0.2 * self.c_open if self.fault("duct_leak") else 0.0
        target = u.duct_target()                     # (conductance, back pressure) of a ducted inlet, or None
        if target is not None:
            c_out, p_back = target
        else:
            c_out, p_back = self.c_open, u.space_pressure()

        def flows(psp: float) -> float:
            q = c_out * math.sqrt(max(0.0, psp - p_back)) + c_leak * math.sqrt(max(0.0, psp))
            return q

        def finish(psp: float, Q: float) -> None:
            self.q_vav = c_out * math.sqrt(max(0.0, psp - p_back)) if Q > 0 else 0.0
        return flows, finish

    def detect(self) -> None:
        if self.hs_name and not self.fault("hs_failed") and self.p_dis > self.p["high_static_setpoint"]:
            self.hs_latched = True

    def contacts(self) -> Dict[str, bool]:
        return {self.hs_name: not self.hs_latched} if self.hs_name else {}

    def action(self, name: str, value: Any = None) -> bool:
        if not self.hs_action or name != self.hs_action:
            return False
        if self.p_dis < self.p["high_static_setpoint"] - 0.2:
            self.hs_latched = False
            return True
        raise ValueError("duct pressure is still above the high static setting")

    def sensors(self) -> List[Sensor]:
        out = [Sensor(self.static_name, lambda: self.p_sp, noise=0.005, digits=3, zero_fault="static_tube_off",
                      lo=-0.05)]
        if self.flow_sensor:
            out.append(Sensor(self.flow_sensor, lambda: self.unit.q_s, noise=15.0, digits=0,
                              zero_fault=f"{self.flow_sensor}_failed", lo=0.0))
        return out

    def page(self) -> Dict[str, Any]:
        return {"type": self.KIND, "tag": self.tag, "static": self.static_name, "hs": self.hs_name,
                "reset": self.hs_action}

    def publish(self, s: Dict[str, Any]) -> None:
        u = self.unit
        s["fan_dp"] = round(u.p_fan, 2)
        s[f"{self.static_name}_actual"] = round(self.p_sp, 3)
        if self.hs_name:
            s[self.hs_name] = not self.hs_latched
            s["hs_tripped"] = self.hs_latched
        if self.terminal != "vav":
            return
        s["discharge_static"] = round(self.p_dis, 2)
        s["vav_demand_cfm"] = round(self.demand, 0)
        s["vav_open_pct"] = round(100.0 * self.c_vav / max(self.c_open * u.aggregate_share(), 1.0), 1)
        s["boxes_cfm"] = round(self.q_boxes, 0)
        s["boxes"] = len(u.boxes)
        s["starved"] = bool(u.q_s > 100 and self.q_vav < 0.95 * self.demand)


# ----------------------------------------------------------------------------- return air

@section_type
class Return(Section):
    """Return air from the zones (aggregate and simulated) with its sensors and smoke detector."""

    KIND = "return"

    def declare(self, m: Meta) -> None:
        sp = self.spec
        self.smoke = sp.get("smoke", "ra_smoke")
        self.co2 = sp.get("co2", "ra_co2")
        self.rh = sp.get("rh", "ra_rh")
        self.temp = sp.get("temp", "ra_temp")
        m.sig(self.co2, "partsPerMillion", "Return air CO2")
        m.sig(self.rh, "percentRelativeHumidity", "Return air humidity")
        m.sig(self.temp, "degreesFahrenheit", "Return air temp")
        m.sig(self.smoke, "", "RA smoke detector contact (closed = normal)", "binary", True)
        m.sig(f"{self.temp}_actual", "degreesFahrenheit", "True return air temp")
        m.fault("ra_smoke_alarm", "Return air smoke detector in alarm", "Safeties")
        m.fault("rat_offset", "RAT sensor offset", "Sensors", "number", 3.0, "°F")
        m.fault("co2_failed", "CO2 sensor failed", "Sensors", "number", 0.0, "ppm")
        m.fault("ra_rh_drift", "RA RH sensor drifted", "Sensors", "number", 10.0, "%RH")

    def contacts(self) -> Dict[str, bool]:
        return {self.smoke: not self.fault("ra_smoke_alarm")}

    def sensors(self) -> List[Sensor]:
        u = self.unit
        pa = psychro.p_atm(0)
        return [
            Sensor(self.co2, lambda: u._ra()[2], noise=5.0, digits=0, failed_fault="co2_failed"),
            Sensor(self.rh, lambda: psychro.rh_from_w(u._ra()[0], u._ra()[1], pa), noise=0.3, digits=1,
                   drift_fault="ra_rh_drift", hi=100.0),
            Sensor(self.temp, lambda: u._ra()[0], noise_param="sensor_noise", digits=2, offset_fault="rat_offset"),
        ]

    def page(self) -> Dict[str, Any]:
        return {"type": self.KIND, "temp": self.temp, "rh": self.rh, "co2": self.co2, "smoke": self.smoke}

    def publish(self, s: Dict[str, Any]) -> None:
        s[self.smoke] = not self.fault("ra_smoke_alarm")
        s[f"{self.temp}_actual"] = round(self.unit._ra()[0], 2)


# ----------------------------------------------------------------------------- the space (aggregate zones)

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


@section_type
class Space(Section):
    """
    The building the unit serves: aggregate zones for the part of the design airflow
    not covered by simulated VAV boxes (lights / equipment, people, envelope to the
    weather station's OAT, supply air), the occupancy schedule, and the zone air that
    returns to the unit.
    """

    KIND = "space"

    def declare(self, m: Meta) -> None:
        sp = self.spec
        for k, v in (("occ_days", "mon-fri"), ("occ_start", 6.0), ("occ_end", 18.0)):
            m.param(k, sp.get(k, v))
        m.param("load_scale", 100.0, ParamInfo("", "Building load", "Conditions", "%", minimum=0, maximum=200),
                condition=True)
        m.param("people", float(sp.get("people", 120.0)))
        m.param("zone_heat_sp", float(sp.get("zone_heat_sp", 70.0)))
        m.param("zone_heat_sp_unocc", float(sp.get("zone_heat_sp_unocc", 60.0)))
        m.param("initial_zone_temp", float(sp.get("initial_zone_temp", 72.0)))
        m.param("clock_start", "")
        m.sig("zone_temp", "degreesFahrenheit", "Aggregate zone temp")
        m.sig("zone_rh", "percentRelativeHumidity", "Aggregate zone RH")
        m.sig("zone_co2", "partsPerMillion", "Aggregate zone CO2")
        m.sig("occupied", "", "Schedule occupied", "binary", False)
        m.sig("sim_clock", "", "Simulated date/time", "text", "")

    def reset(self) -> None:
        pa = psychro.p_atm(0)
        self.tz = self.p["initial_zone_temp"]
        self.wz = psychro.w_from_rh(self.tz, 45.0, pa)
        self.co2 = 450.0

    def occupied(self, now) -> bool:
        days = str(self.p["occ_days"]).lower()
        if "-" in days:
            a, b = days.split("-")
            allowed = WEEKDAYS[WEEKDAYS.index(a):WEEKDAYS.index(b) + 1]
        else:
            allowed = [x.strip() for x in days.split(",")]
        hour = now.hour + now.minute / 60.0
        return WEEKDAYS[now.weekday()] in allowed and self.p["occ_start"] <= hour < self.p["occ_end"]

    def return_air(self, q_vav: float, occ: bool) -> Tuple[float, float, float]:
        """Return air (temp, humidity ratio, CO2): airflow-weighted mix of the aggregate zone and the simulated zones."""
        u = self.unit
        plenum = 1.5 if occ else 0.5
        parts = [(max(q_vav, 0.0), self.tz, self.wz, self.co2)]
        for b in u.boxes:
            parts.append((max(b.q, 0.0), b.tz, b.wz, b.co2))
        total = sum(q for q, *_ in parts)
        if total < 10.0:
            share = u.aggregate_share()
            boxes = u.boxes
            if share > 0 or not boxes:
                return self.tz + plenum, self.wz, self.co2
            n = len(boxes)
            return (sum(b.tz for b in boxes) / n + plenum, sum(b.wz for b in boxes) / n, sum(b.co2 for b in boxes) / n)
        t = sum(q * tz for q, tz, _, _ in parts) / total
        w = sum(q * wz for q, _, wz, _ in parts) / total
        c = sum(q * co2 for q, _, _, co2 in parts) / total
        return t + plenum, w, c

    def step(self, h: float, occ: bool, q_vav: float, sa: AirState, co2_sa: float, t_oa: float, w_oa: float,
             q_infil: float, pa: float) -> None:
        p = self.p
        share = self.unit.aggregate_share()
        scale = p["load_scale"] / 100.0 * share
        people = p["people"] * share if occ else 0.0
        sp = self.spec
        internal = scale * ((sp.get("load_occ_btuh", 410000.0) if occ else sp.get("load_unocc_btuh", 80000.0))
                            + 250.0 * people)                                      # Btu/h lights/equip + people
        env = sp.get("env_ua", 3000.0) * share * (t_oa - self.tz)
        supply = SENSIBLE * q_vav * (sa.t - self.tz)
        heat_sp = p["zone_heat_sp"] if occ else p["zone_heat_sp_unocc"]
        net = internal + env + supply
        C_z = sp.get("c_zone", 30000.0) * max(share, 0.05)
        tz_new = self.tz + net / C_z * h / 3600.0
        if tz_new < heat_sp:
            tz_new = max(tz_new, min(heat_sp, self.tz + 0.02 * h))   # VAV reheat / perimeter heat holds heating setpoint
        self.tz = tz_new
        m_zone = sp.get("m_zone", 18000.0) * max(share, 0.05)   # lb dry air in the aggregate zones
        latent_lb_h = scale * people * 0.2
        dw = (AIR_LB_PER_CFM_H * q_vav * (sa.w - self.wz) + latent_lb_h
              + AIR_LB_PER_CFM_H * q_infil * (w_oa - self.wz)) / m_zone
        self.wz = max(0.0005, self.wz + dw * h / 3600.0)
        w_satz = psychro.w_sat(self.tz, pa)
        self.wz = min(self.wz, w_satz)
        vol = sp.get("volume", 600000.0) * max(share, 0.05)     # ft3
        gen = people * 0.0105                             # cfm CO2
        dco2 = (q_vav * (co2_sa - self.co2) + gen * 1e6 + sp.get("leak_cfm", 300.0) * share * (420.0 - self.co2)) / vol
        self.co2 += dco2 * h / 60.0

    def publish(self, s: Dict[str, Any]) -> None:
        pa = psychro.p_atm(0)
        s["zone_temp"] = round(self.tz, 2)
        s["zone_rh"] = round(psychro.rh_from_w(self.tz, self.wz, pa), 1)
        s["zone_co2"] = round(self.co2, 0)


# ----------------------------------------------------------------------------- dampers (DOAS)

@section_type
class Damper(Section):
    """
    A damper on its own actuator: two-position (BO, spring return) or modulating (2-10 V),
    with an optional end switch (BI, closed = proven open).  On the supply or the exhaust path.
    """

    KIND = "damper"

    def declare(self, m: Meta) -> None:
        sp, t = self.spec, self.tag
        self.signal = sp.get("signal", f"{t}_dmpr")
        self.two_position = str(sp.get("control", "two_position")) == "two_position"
        self.fail_open = str(sp.get("fail", "closed")).lower() == "open"
        self.es = sp.get("end_switch")
        self.name = sp.get("name", f"{t.upper()} damper")
        self.c_open = float(sp.get("c_open", 20000.0))     # cfm at 1 in. w.c. fully open
        if self.two_position:
            m.bo(self.signal, f"{self.name} open command")
        else:
            m.ao(self.signal, f"{self.signal} signal, % of 10 V")
        m.sig(f"{t}_dmpr_pos", "percent", f"{self.name} position")
        g = "Dampers"
        m.fault(f"{t}_actuator_failed", f"{self.name} actuator failed (springs {'open' if self.fail_open else 'closed'})", g)
        m.fault(f"{t}_damper_stuck", f"{self.name} stuck", g, "number", 0.0, "%", "Stuck position")
        if self.es:
            m.sig(self.es, "", f"{self.name} end switch (closed = proven open)", "binary", False)
            m.fault(f"{self.es}_failed_open", f"{self.name} end switch failed open (never proves)", g)
            m.fault(f"{self.es}_failed_closed", f"{self.name} end switch failed closed (always proven)", g)

    def reset(self) -> None:
        self.act = Actuator(float(self.spec.get("stroke_s", 60.0)), 1.0 if self.fail_open else 0.0)
        self.pos = self.act.pos

    def actuate(self, h: float) -> None:
        u, t = self.unit, self.tag
        cmd = (1.0 if u.inputs[self.signal] else 0.0) if self.two_position else signal_2_10(float(u.inputs[self.signal]))
        stuck = u.fault_value(f"{t}_damper_stuck") / 100.0 if u.fault(f"{t}_damper_stuck") else None
        self.pos = self.act.step(h, cmd, not u.fault(f"{t}_actuator_failed") and u.power_ok, stuck)

    def conductance(self) -> float:
        return self.c_open * damper_fraction(self.pos)

    def k(self, design_cfm: float) -> float:
        return 1.0 / self.conductance() ** 2

    def proven(self) -> bool:
        if self.es and self.fault(f"{self.es}_failed_open"):
            return False
        if self.es and self.fault(f"{self.es}_failed_closed"):
            return True
        return self.pos >= 0.95

    def page(self) -> Dict[str, Any]:
        return {"type": self.KIND, "tag": self.tag, "label": self.spec.get("short", self.tag.upper()),
                "pos": f"{self.tag}_dmpr_pos", "es": self.es}

    def publish(self, s: Dict[str, Any]) -> None:
        s[f"{self.tag}_dmpr_pos"] = round(100.0 * self.pos, 1)
        if self.es:
            s[self.es] = self.proven()


# ----------------------------------------------------------------------------- energy wheel (DOAS)

@section_type
class EnergyWheel(_FanBase):
    """
    Enthalpy wheel between the supply and exhaust streams, turned by a small drive.  (A: no
    manufacturer's data)  Sensible / latent effectiveness at full speed and design airflow,
    falling with speed (1 - e^-4N) and rising at lower face velocity.  Frost builds when the
    exhaust leaves the wheel saturated below 20 °F: effectiveness drops and the exhaust-side
    pressure drop rises; slowing or stopping the wheel defrosts it.
    """

    KIND = "energy_wheel"
    FROST_F = 20.0

    def declare(self, m: Meta) -> None:
        sp, t = self.spec, self.tag
        self.names = [t]
        self.labels = {t: sp.get("label", "Wheel")}
        self.model_param = sp.get("model_param", "fan_drive_model")
        self.override_param = sp.get("override_param", f"{t}_drive")
        self.rot = sp.get("rotation", f"{t}_rot")
        self.ex_lat = sp.get("exhaust_lat", "ex_lat")
        self.dp_name = sp.get("dp", f"{t}_dp")
        self.loss_ex_in = float(sp.get("loss_exhaust", 0.6))
        m.param(self.model_param, str(sp.get("drive_model", "ach580")))
        m.param(self.override_param, {})
        m.param(f"{t}_eff_sensible", float(sp.get("eff_sensible", 0.75)))
        m.param(f"{t}_eff_latent", float(sp.get("eff_latent", 0.70)))
        m.param(f"{t}_rpm_max", float(sp.get("rpm_max", 20.0)))
        self._declare_drive(m, t, self.labels[t])
        m.sig(self.rot, "", "Wheel rotation sensor (closed = turning)", "binary", False)
        m.sig(self.ex_lat, "degreesFahrenheit", "Exhaust air leaving the wheel")
        m.sig(self.dp_name, "inchesOfWater", "Wheel exhaust-side differential pressure")
        for k, u, d in ((f"{t}_rpm", "revolutionsPerMinute", "Wheel speed"),
                        (f"{t}_eff_s", "percent", "Wheel sensible effectiveness"),
                        (f"{t}_eff_l", "percent", "Wheel latent effectiveness"),
                        (f"{t}_frost", "percent", "Frost on the wheel"),
                        (f"{self.ex_lat}_actual", "degreesFahrenheit", "True exhaust leaving the wheel")):
            m.sig(k, u, d)
        g = "Energy wheel"
        m.fault(f"{t}_belt_broken", "Wheel drive belt broken (motor runs, wheel stops)", g)
        m.fault(f"{t}_seized", "Wheel seized (motor stalls)", g)
        m.fault(f"{t}_frosting", "Wheel frosting (forced)", g)
        m.fault(f"{t}_cross_leak", "Exhaust carry-over into the supply (cross leakage, purge failed)", g)
        m.fault(f"{self.rot}_failed", "Rotation sensor failed open", "Sensors")

    def reset(self) -> None:
        motor = dict(self.spec.get("motor") or {"motor_amps": 1.8, "motor_kw": 0.37, "max_amps": 2.6, "inertia_h": 1.0})
        self.drive = self._build_drive(self.tag, motor)
        self.drives = {self.tag: self.drive}
        self.frost = 0.0
        self.rpm = 0.0
        self.eps_s = self.eps_l = 0.0
        t0 = self.p.get("initial_zone_temp", 72.0)
        self.t_ex, self.w_ex = t0, 0.008

    in_chain = False                                  # the wheel drive is not in the fan safety chain

    def load_fn(self, d: str):
        u = self.unit
        if u.fault(f"{self.tag}_seized"):
            return lambda s: 1.8                      # locked wheel: the drive current-limits / trips
        if u.fault(f"{self.tag}_belt_broken"):
            return lambda s: 0.05 * s
        return lambda s: 0.3 + 0.1 * s

    def turning(self) -> bool:
        u = self.unit
        return not (u.fault(f"{self.tag}_belt_broken") or u.fault(f"{self.tag}_seized"))

    def k_exhaust(self, design_cfm: float) -> float:
        return self.loss_ex_in * (1.0 + 3.0 * self.frost) / design_cfm ** 2

    def air(self, h: float, a: AirState, q: float, q_coil: float, pa: float) -> AirState:
        u, p, t = self.unit, self.p, self.tag
        self.rpm = self.drive.speed_pu * p[f"{t}_rpm_max"] if self.turning() else 0.0
        N = self.rpm / p[f"{t}_rpm_max"]
        e = u.exhaust_air_in()
        q_e = max(0.0, u.q_e)
        cs, ce = max(q, 0.0), q_e
        D = p["design_cfm"]
        speed_f = (1.0 - math.exp(-4.0 * N)) / (1.0 - math.exp(-4.0)) if N > 0 else 0.0
        q_avg = max(0.1 * D, 0.5 * (cs + ce))
        face = max(0.85, min(1.15, (D / q_avg) ** 0.2))
        degrade = 1.0 - 0.6 * self.frost
        self.eps_s = p[f"{t}_eff_sensible"] * speed_f * face * degrade
        self.eps_l = p[f"{t}_eff_latent"] * speed_f * face * degrade
        if cs < 50.0 or ce < 50.0:
            self.t_ex += (e.t - self.t_ex) * min(1.0, h / 120.0)
            self.w_ex = e.w
            self.frost = max(0.0, self.frost - h / 600.0)
            return a
        cmin = min(cs, ce)
        t_s = a.t + self.eps_s * cmin / cs * (e.t - a.t)
        w_s = a.w + self.eps_l * cmin / cs * (e.w - a.w)
        t_e = e.t - self.eps_s * cmin / ce * (e.t - a.t)
        w_e = e.w - self.eps_l * cmin / ce * (e.w - a.w)
        w_sat = psychro.w_sat(t_e, pa)
        saturated = w_e >= 0.98 * w_sat
        w_e = min(w_e, w_sat)
        self.t_ex, self.w_ex = t_e, w_e
        if u.fault(f"{t}_frosting") or (saturated and t_e < self.FROST_F and N > 0.05):
            self.frost = min(1.0, self.frost + h / 1800.0)
        else:
            self.frost = max(0.0, self.frost - h / 600.0)
        co2 = a.co2
        if u.fault(f"{t}_cross_leak"):
            t_s, w_s, co2 = 0.95 * t_s + 0.05 * e.t, 0.95 * w_s + 0.05 * e.w, 0.95 * co2 + 0.05 * e.co2
        return AirState(t_s, w_s, co2)

    def sensors(self) -> List[Sensor]:
        u = self.unit
        return [Sensor(self.ex_lat, lambda: self.t_ex, noise_param="sensor_noise", digits=2),
                Sensor(self.dp_name, lambda: self.k_exhaust(u.exhaust_design_cfm()) * u.q_e * u.q_e, noise=0.003,
                       digits=3)]

    def page(self) -> Dict[str, Any]:
        t = self.tag
        return {"type": self.KIND, "tag": t, "label": self.spec.get("short", "WHEEL"), "rot": self.rot,
                "ex_lat": self.ex_lat, "dp": self.dp_name, "rpm": f"{t}_rpm", "eff_s": f"{t}_eff_s",
                "eff_l": f"{t}_eff_l", "frost": f"{t}_frost"}

    def publish(self, s: Dict[str, Any]) -> None:
        t = self.tag
        s[self.rot] = bool(self.rpm > 1.0 and not self.unit.fault(f"{self.rot}_failed"))
        s[f"{t}_rpm"] = round(self.rpm, 1)
        s[f"{t}_eff_s"] = round(100.0 * self.eps_s, 1)
        s[f"{t}_eff_l"] = round(100.0 * self.eps_l, 1)
        s[f"{t}_frost"] = round(100.0 * self.frost, 0)
        s[f"{self.ex_lat}_actual"] = round(self.t_ex, 2)


@section_type
class ExhaustAir(Section):
    """The air entering the exhaust path (space air): its temperature and humidity sensors."""

    KIND = "exhaust_air"

    def declare(self, m: Meta) -> None:
        sp = self.spec
        self.temp = sp.get("temp", "ea_temp")
        self.rh = sp.get("rh", "ea_rh")
        m.sig(self.temp, "degreesFahrenheit", "Exhaust air temp (entering the wheel)")
        m.sig(self.rh, "percentRelativeHumidity", "Exhaust air humidity")
        m.sig("ea_cfm", "cubicFeetPerMinute", "Exhaust airflow")
        m.sig("building_p", "inchesOfWater", "Building pressure")
        m.fault(f"{self.temp}_offset", "EA temp sensor offset", "Sensors", "number", 3.0, "°F")

    def sensors(self) -> List[Sensor]:
        u = self.unit
        pa = psychro.p_atm(0)
        return [Sensor(self.temp, lambda: u.exhaust_air_in().t, noise_param="sensor_noise", digits=2,
                       offset_fault=f"{self.temp}_offset"),
                Sensor(self.rh, lambda: psychro.rh_from_w(u.exhaust_air_in().t, u.exhaust_air_in().w, pa), noise=0.3,
                       digits=1, hi=100.0)]

    def page(self) -> Dict[str, Any]:
        return {"type": self.KIND, "temp": self.temp, "rh": self.rh}

    def publish(self, s: Dict[str, Any]) -> None:
        s["ea_cfm"] = round(self.unit.q_e, 0)
        s["building_p"] = round(self.unit.space_pressure(), 3)


# ----------------------------------------------------------------------------- ducted inlet (air from another unit)

@section_type
class DuctedInlet(Damper):
    """
    Air from another unit's supply duct (a DOAS) into this unit's mixing plenum, through an
    isolation damper (2-position, end switch) with an entering air temperature sensor.
    The source's duct sees this damper and the mixing plenum pressure behind it; this unit
    gets the source's airflow and air (docs/AHU_SECTIONS_DESIGN.md, section 6).
    """

    KIND = "ducted_inlet"

    def declare(self, m: Meta) -> None:
        self.spec.setdefault("name", f"{self.tag.upper()} air damper")
        self.spec.setdefault("c_open", 11200.0)       # 5,000 cfm at 0.2 in. w.c. fully open (A)
        super().declare(m)
        self.temp = self.spec.get("temp", f"{self.tag}_temp")
        m.sig(self.temp, "degreesFahrenheit", f"{self.tag.upper()} air entering the mixing plenum")
        m.sig(f"{self.tag}_cfm", "cubicFeetPerMinute", f"Airflow from {self.tag.upper()}")
        self.source = None                            # the unit whose duct feeds this inlet (oa_from)

    def reset(self) -> None:
        super().reset()
        self.t_in = self.p.get("initial_zone_temp", 72.0)

    def flow(self) -> float:
        src = self.source
        return max(0.0, src.duct.q_vav) if src is not None and src.duct is not None else 0.0

    def stream(self) -> Optional[AirState]:
        src = self.source
        if src is None or self.flow() <= 1.0:
            return None
        return AirState(src.t_sa, src.w_sa, src.co2_sa)

    def track(self, h: float, t_plenum: float) -> None:
        a = self.stream()
        target = a.t if a is not None else t_plenum
        self.t_in += (target - self.t_in) * min(1.0, h / 20.0)

    def sensors(self) -> List[Sensor]:
        return [Sensor(self.temp, lambda: self.t_in, noise_param="sensor_noise", digits=2)]

    def page(self) -> Dict[str, Any]:
        return {**super().page(), "type": self.KIND, "temp": self.temp, "cfm": f"{self.tag}_cfm"}

    def publish(self, s: Dict[str, Any]) -> None:
        super().publish(s)
        s[f"{self.tag}_cfm"] = round(self.flow(), 0)
