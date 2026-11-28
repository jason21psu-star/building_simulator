"""
AERCO Benchmark 4000 condensing boiler with the Edge [i] controller, controlled by a
BAS over BACnet (or Modbus).  Built from the manuals (docs/AERCO_BMK_DESIGN.md):

  * Edge Controller Communications Manual, OMM-0140
    (section 2: BAS menus; 4: BACnet objects, tables 4-1 / 4-2; 5: Modbus point
    list, tables 5-1 / 5-2; 6: fault / status codes, table 6)
  * Benchmark 750-6000 with Edge [i] Operation-Maintenance Manual, OMM-0145 GF-218
    (section 2: menus; 3: start sequence, start / stop levels table 3-1a, BMK4000
    air/fuel valve table 3-7a; 4.8: over-temperature switches; 5: safety tests)

How the BAS commands it:
  There is no enable point.  The Edge's SH Operating Mode (AV12) and Remote Signal
  (AV13 = 3, BAS) select what it listens to.  In Direct Drive the BAS writes the
  air/fuel valve position (AV1 Net Direct Drive): the unit starts when the command
  reaches the Start Level (27 %) and stops at the Stop Level (23 %).  In Remote Setpt
  the BAS writes a temperature (AV0 Net Remote Setpt) and the Edge runs its own PID.
  Remote Disable Code (AV80) 85 disables the unit, 0 enables it.  If the BAS stops
  writing for the BAS Comm Timeout the unit goes to its Unit Failsafe Mode.

Message types (table 6): a "Fault" clears itself once its cause has gone; a
"Fault, Reset" needs CLEAR on the Edge; a "Warning" keeps the unit running.

Values in neither manual are marked (A).
"""

from __future__ import annotations

import bisect
import random
from collections import deque
from typing import Any, Dict, List, Optional, Set

from ...base import ParamInfo
from ..vendor import register
from .base import Boiler

# ---------------------------------------------------------------- codes (OMM-0140 table 6, the ones the model uses)

MESSAGE_CODES = {
    0: "NO FAULTS", 1: "Disabled", 2: "Standby", 3: "Demand Delay", 4: "Purging", 5: "Ignition Trial",
    6: "Flame Proven", 7: "Warmup", 8: "High Water Temp Switch Open", 9: "Low Water Level",
    10: "Low Gas Pressure Fault", 11: "Gas Pressure Fault", 12: "Interlock Open", 13: "Delayed Interlock Open",
    20: "SSOV Fault During Ignition", 22: "Flame Loss During Ignition", 23: "Flame Loss During Run",
    25: "Loss of Power", 38: "Wait", 39: "Direct Drive Signal Fault", 40: "Remote Setpt Signal Fault",
    42: "Outlet Temp Sensor Fault", 44: "High Water Temp", 49: "Wait Ignition Retry", 50: "WaitFault Purge",
    51: "Wait Retry Pause", 54: "Warning Exhaust Temp High", 55: "Exhaust Temp High",
    56: "Inlet Water Temp Sensor Short", 57: "Inlet Water Temp Sensor Open", 69: "Pre Ignition",
    70: "Cleaning Igniter", 71: "Too Many Cycles In 24 Hours", 98: "BAS System Disable",
    105: "No BAS Communication",
}
FAULT_RESET = {8, 9, 10, 11, 13, 20, 22, 23, 55}          # need CLEAR once the cause has gone
FAULT_AUTO = {12, 25, 39, 40, 42, 44, 71}                 # restart by themselves
WARNINGS = {54, 56, 57, 98, 105}
UNIT_STATUS = {0: "Disabled", 1: "Standby", 2: "Manual", 3: "Remote", 4: "Auto", 5: "Fault"}
OP_MODES = {0: "Constant Setpt", 1: "Remote Setpt", 2: "Direct Drive", 3: "Combination", 4: "Outdoor Reset"}
REMOTE_SIGNALS = {0: "4-20mA/1-5V", 1: "0-20mA/0-5V", 2: "Network", 3: "BAS", 4: "BST (PWM) Input"}

AERCO_FAULTS = {
    "ignition_fail": "no flame at ignition (22 Flame Loss During Ignition)",
    "flame_unstable": "flame drops out while running (ignition retry, then 23 Flame Loss During Run)",
    "high_limit_trip": "over-temperature limit switch open (8 High Water Temp Switch Open)",
    "lwco_trip": "low water level (9 Low Water Level)",
    "flow_sw_open": "flow switch on the Remote Interlock failed open (12 Interlock Open)",
    "flow_sw_stuck": "flow switch stuck closed (fires without flow: 44 / 8)",
    "flue_blocked": "blocked exhaust: exhaust temperature rises (54 warning, then 55 Exhaust Temp High)",
    "gas_valve": "SSOV does not prove open at ignition (20 SSOV Fault During Ignition)",
    "hx_scaled": "scaled heat exchanger (high exhaust temp, low efficiency)",
    "supply_sensor_open": "outlet sensor open (42 Outlet Temp Sensor Fault)",
    "supply_sensor_short": "outlet sensor shorted (42 Outlet Temp Sensor Fault)",
    "return_sensor_open": "inlet sensor open (57 warning, keeps running)",
    "return_sensor_short": "inlet sensor shorted (56 warning, keeps running)",
    "comm_loss": "Edge BACnet / Modbus port offline (BAS Comm Timeout, then Unit Failsafe Mode)",
    "gas_pressure": "low gas pressure switch open (10 Low Gas Pressure Fault)",
    "louver_fail": "louver end switch on the Delayed Interlock fails open (13 Delayed Interlock Open)",
}

# ---------------------------------------------------------------- integration (OMM-0140 tables 4-1 / 4-2, 5-1 / 5-2)
# key, BACnet (kind, instance, name), Modbus register, units, role, Modbus encoding
_F, _PCT, _N, _S = "degreesFahrenheit", "percent", "noUnits", "seconds"
_AV = [  # (instance, name, key, units, Modbus holding register) - written by the BAS
    (0, "Net Remote Setpt", "remote_sp", _F, 40001),
    (1, "Net Direct Drive", "direct_drive", _PCT, 40002),
    (4, "SH Setpoint:", "sh_sp", _F, 40005),
    (12, "SH Operating Mode", "op_mode", _N, 40013),
    (13, "Remote Signal", "remote_signal", _N, 40016),        # table 5-2 lists it at 40016
    (18, "Setpoint Low Limit:", "sp_lo", _F, 40019),
    (19, "Setpoint High Limit:", "sp_hi", _F, 40020),
    (20, "Temperature High Limit:", "temp_hi_limit", _F, 40021),
    (21, "Max Valve Position:", "max_valve", _PCT, 40022),
    (22, "Pump Off Delay", "pump_off_delay", "minutes", 40023),
    (23, "Auxiliary Delay:", "aux_delay", _S, 40024),
    (24, "Unit Failsafe Mode", "failsafe_mode", _N, 40025),
    (25, "Low Fire Timer:", "low_fire_s", _S, 40026),
    (44, "Purge Timer:", "purge_s", _S, 40045),
    (45, "Post Purge Timer:", "post_purge_s", _S, 40046),
    (46, "Ignition Position:", "ign_position", _PCT, 40047),
    (47, "Stop Valve Position:", "stop_level", _PCT, 40048),
    (48, "Start Valve Position:", "start_level", _PCT, 40049),
    (49, "On Delay:", "on_delay_s", _S, 40050),
    (80, "Remote Disable Code", "remote_disable", _N, 40081),
]
_AI = [  # (instance, name, key, units, Modbus input register, encoding) - read only
    (0, "Message Code", "msg_code", _N, 30001, 1),
    (1, "Unit Status", "unit_status", _N, 30002, 1),
    (2, "Outlet:", "outlet", _F, 30003, 1),
    (3, "Lower Inlet:", "inlet", _F, 30004, 1),
    (4, "Air Inlet:", "air_inlet", _F, 30005, 1),
    (5, "Outside Temp:", "oat", _F, 30006, 1),
    (6, "Exhaust:", "exhaust", _F, 30007, 1),
    (7, "Feed Forward:", "ffwd", _F, 30008, 1),
    (8, "Current Valve Position:", "valve_pos", _PCT, 30009, 1),
    (9, "O2:", "o2", _PCT, 30010, 100),                      # (A) 0.01 %/bit ("24.00%")
    (11, "Run Cycles:", "run_cycles", _N, 30012, "u32"),     # (A) listed at 30013: 32-bit in 30012-30013
    (13, "Run Hours:", "run_hours", "hours", 30014, "u32"),  # (A) listed at 30015: 32-bit in 30014-30015
    (15, "Flame Strength:", "flame_strength", _PCT, 30016, 1),
    (16, "Active Setpoint Temp:", "active_sp", _F, 30017, 1),
    (17, "PID Output", "pid_output", _PCT, 30018, 1),
    (18, "SET Valve Position", "set_valve", _PCT, 30019, 1),
    (19, "Communication Address:", "comm_addr", _N, 30044, 1),  # table 5-1 lists it at 30044
    (64, "Manifold Gas Pressure", "gas_press", _N, 30065, 1),
    (147, "Software Version", "sw_version", _N, 30148, 100),  # (A) 5.09 -> 509
    (151, "Fuel Type", "fuel_type", _N, 30152, 1),
    (152, "Unit Mode", "unit_mode", _N, 30153, 1),
]
AERCO_OBJECTS = ([("analog-value", n, name, key, u, "cmd") for n, name, key, u, _r in _AV]
                 + [("analog-input", n, name, key, u, None) for n, name, key, u, _r, _e in _AI])
AERCO_MODBUS_OBJECTS = ([("holding-register", r, name, key, u, "cmd", 1.0) for _n, name, key, u, r in _AV]
                        + [("input-register", r, name, key, u, None, e) for _n, name, key, u, r, e in _AI])
TEMP_KEYS = {key for _n, _name, key, u, *_r in _AV + _AI if u == _F}

# what the BAS may write (table 4-2 Min / Max), in °F
CMD_RANGES_F: Dict[str, Any] = {
    "remote_sp": (0, 9999), "direct_drive": (0, 9999), "sh_sp": (20, 245), "op_mode": (0, 4),
    "remote_signal": (0, 4), "sp_lo": (40, 245), "sp_hi": (20, 220), "temp_hi_limit": (40, 210),
    "max_valve": (40, 100), "pump_off_delay": (0, 30), "aux_delay": (0, 240), "failsafe_mode": (0, 1),
    "low_fire_s": (2, 600), "purge_s": (5, 60), "post_purge_s": (0, 60), "ign_position": (5, 60),
    "stop_level": (0, 40), "start_level": (0, 40), "on_delay_s": (0, 600), "remote_disable": frozenset({0, 85}),
}

# ---------------------------------------------------------------- BMK4000 natural gas (OMM-0145 tables 3-1a, 3-7a)

VALVE_PCT = [23.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
INPUT_PCT = [5.7, 11.4, 20.6, 30.1, 42.1, 59.7, 77.7, 89.6, 100.0]
LOWEST_FIRING_VALVE = 30.0           # what the demo writes as its lowest firing command (above the 27 % start level)

# sequence timings: OMM-0145 section 3 unless marked (A)
SPARK_CLEAN_S = 7.0                  # spark cleaning (manual default)
PRE_IGNITION_S = 1.0                 # (A) SSOV proof of opening
FLAME_DETECT_S = 1.5                 # (A) flame seen this far into the trial (up to 4 s allowed)
TRIAL_S = 4.0
FLAME_PROVEN_S = 2.0                 # continuous flame before "Flame Proven"
WARMUP_S = 120.0                     # "Warmup" for 2 minutes, initial warm-up only
FAULT_PURGE_S = 15.0                 # flame loss while running: shutdown purge (OMM 5, BMK750-2000; A for the 4000)
RETRY_PAUSE_S = 30.0                 # re-ignition delay
RETRY_WINDOW_S = 600.0               # (A) a second flame loss this soon after a retry: 23
VALVE_SLEW = 1.0                     # (A) % per second
HIGH_TEMP_RESTART_DROP_F = 5.0       # (A) 44 clears this far below the Temperature High Limit
EXHAUST_WARN_F, EXHAUST_FAULT_F = 210.0, 230.0   # (A) Exhaust Safety, polypropylene vent
MAX_CYCLES_24H = 200                 # (A)
NO_BAS_WARNING_S = 300.0             # 105 after 5 minutes
PB_F, INTEGRAL_RPM = 70.0, 1.0       # (A) Edge PID defaults: proportional band, integral (repeats / min)
SENSOR_OPEN_F, SENSOR_SHORT_F = -40.0, 302.0

SEQ_MSG = {"standby": 2, "aux": 38, "purge": 4, "clean": 70, "preign": 69, "trial": 5, "proven": 6,
           "lowfire": 6, "warmup": 7, "run": 6, "postpurge": 4, "fault_purge": 50, "retry_pause": 51}
SEQ_TEXT = {"standby": "Standby", "aux": "Auxiliary Delay", "purge": "Purging", "clean": "Cleaning Igniter",
            "preign": "Pre Ignition", "trial": "Ignition Trial", "proven": "Flame Proven", "lowfire": "Low Fire",
            "warmup": "Warmup", "run": "Flame Proven", "postpurge": "Post Purge", "fault_purge": "WaitFault Purge",
            "retry_pause": "Wait Retry Pause"}
STARTING = ("aux", "purge", "clean", "preign", "trial", "fault_purge", "retry_pause")
FIRING = ("proven", "lowfire", "warmup", "run")


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def valve_to_input(valve: float) -> float:
    """Air/fuel valve % open -> energy input % of full capacity (table 3-7a, interpolated)."""
    if valve <= VALVE_PCT[0]:
        slope = (INPUT_PCT[1] - INPUT_PCT[0]) / (VALVE_PCT[1] - VALVE_PCT[0])
        return max(0.0, INPUT_PCT[0] - (VALVE_PCT[0] - valve) * slope)
    i = min(len(VALVE_PCT) - 1, bisect.bisect_left(VALVE_PCT, valve))
    v0, v1, p0, p1 = VALVE_PCT[i - 1], VALVE_PCT[i], INPUT_PCT[i - 1], INPUT_PCT[i]
    return min(100.0, p0 + (valve - v0) * (p1 - p0) / (v1 - v0))


def input_to_valve(pct: float) -> float:
    """Energy input % -> valve % (the inverse of table 3-7a)."""
    if pct <= INPUT_PCT[0]:
        return VALVE_PCT[0]
    i = min(len(INPUT_PCT) - 1, bisect.bisect_left(INPUT_PCT, pct))
    p0, p1, v0, v1 = INPUT_PCT[i - 1], INPUT_PCT[i], VALVE_PCT[i - 1], VALVE_PCT[i]
    return min(100.0, v0 + (pct - p0) * (v1 - v0) / (p1 - p0))


def f_to_c(f: float) -> float:
    return (f - 32.0) * 5.0 / 9.0


def c_to_f(c: float) -> float:
    return c * 9.0 / 5.0 + 32.0


@register
class AercoBenchmark(Boiler):
    MODEL = "aerco_bmk"
    MAKE = "AERCO"
    DISPLAY = "AERCO Benchmark 4000 (Edge [i])"
    SHORT = "AERCO BMK4000"
    PROTOCOL = "bacnet"
    INTEGRATION = "Edge BACnet objects (OMM-0140 tables 4-1 / 4-2)"
    DEVICE_MODEL_NAME = "AERCO Benchmark Edge [i] BACnet (simulated)"
    DEFAULT_DESCRIPTION = "AERCO Benchmark 4000 condensing boiler"
    OBJECTS = AERCO_OBJECTS
    BMS_MODES = ("rate", "setpoint")
    WARNING_FAULTS = ("return_sensor_open", "return_sensor_short")
    ROLES = {"enable": "remote_disable", "rate_cmd": "direct_drive", "sp_cmd": "remote_sp",
             "firing": "valve_pos", "flame": "flame_strength", "supply_t": "outlet", "return_t": "inlet",
             "alarm": "unit_status", "pump_request": None, "flow_switch": "msg_code", "local": "unit_status"}
    PANEL = ["enable", "clear"]
    PANEL_LABELS = {"enable": "Enable / Disable", "clear": "CLEAR"}
    PANEL_PARAMS = {
        "bas_timeout_s": ParamInfo("", "BAS Comm Timeout (Comm & Network > BAS)", "Edge", "s", minimum=5,
                                   maximum=600),
        "failsafe_sp": ParamInfo("", "Unit Failsafe Setpoint", "Edge", "°F", minimum=60, maximum=160),
        "demand_offset_f": ParamInfo("", "Demand Offset", "Edge", "°F", minimum=0, maximum=25),
        "shutoff_delay_f": ParamInfo("", "Shutoff Delay Temp", "Edge", "°F", minimum=0, maximum=25),
    }
    SETTINGS = {
        "bms_type": "rate",                 # rate = Direct Drive, setpoint = Remote Setpt (plant boiler_bms_mode)
        "bas_temp_format": "F",             # BAS Temp Format: F or C
        "allow_system_disable": True,       # (A) Allow System Disable = Yes on this site
        "bas_timeout_s": 60.0,              # (A)
        "failsafe_sp": 140.0,               # (A) 60-160 °F
        "demand_offset_f": 0.0,             # (A)
        "shutoff_delay_f": 10.0,            # (A)
        # the AV settings (power-up values; the BAS may write them)
        "remote_sp": 0.0, "direct_drive": 0.0, "sh_sp": 130.0, "op_mode": 2.0, "remote_signal": 3.0,
        "sp_lo": 60.0, "sp_hi": 200.0, "temp_hi_limit": 200.0, "max_valve": 100.0,
        "pump_off_delay": 2.0, "aux_delay": 30.0, "failsafe_mode": 0.0, "low_fire_s": 2.0, "purge_s": 7.0,
        "post_purge_s": 0.0, "ign_position": 45.0, "stop_level": 23.0, "start_level": 27.0,
        "on_delay_s": 30.0, "remote_disable": 0.0,
    }
    FAULTS = AERCO_FAULTS
    CODE_TABLES = {"message": MESSAGE_CODES, "unit_status": UNIT_STATUS}
    CONDENSING = True

    # ---------------------------------------------------------------- class-level helpers
    @classmethod
    def _celsius(cls, cfg: Optional[Dict[str, Any]]) -> bool:
        return str(cls.settings_for(cfg or {})["bas_temp_format"]).strip().upper().startswith("C")

    @classmethod
    def objects_for(cls, cfg: Optional[Dict[str, Any]] = None) -> List[tuple]:
        if not cls._celsius(cfg):
            return cls.OBJECTS
        return [(*o[:4], "degreesCelsius" if o[4] == _F else o[4], *o[5:]) for o in cls.OBJECTS]

    @classmethod
    def cmd_range(cls, key: str, cfg: Optional[Dict[str, Any]] = None) -> Any:
        r = CMD_RANGES_F.get(key)
        if r is None or key not in TEMP_KEYS or key == "remote_sp" or not cls._celsius(cfg):
            return r
        return (round(f_to_c(r[0]), 1), round(f_to_c(r[1]), 1))

    @classmethod
    def cmd_default(cls, key: str, cfg: Dict[str, Any]) -> Any:
        st = cls.settings_for(cfg)
        v = float(st.get(key, 0.0))
        if key == "op_mode":
            v = 1.0 if str(st["bms_type"]).lower() == "setpoint" else 2.0
        if key in TEMP_KEYS and cls._celsius(cfg) and key != "remote_sp":
            v = round(f_to_c(v), 1)
        return v

    @classmethod
    def bas_setup_writes(cls, mode: str = "") -> Dict[str, Any]:
        """SH Operating Mode (Direct Drive / Remote Setpt) and Remote Signal = BAS."""
        return {"op_mode": 1.0 if mode == "setpoint" else 2.0, "remote_signal": 3.0}

    @classmethod
    def encode_role(cls, role: str, value: Any, settings: Optional[Dict[str, Any]] = None) -> Any:
        """enable -> Remote Disable Code 0 / 85; firing % of input -> valve % (inverse of table 3-7a)."""
        if role == "enable":
            return 0.0 if value else 85.0
        if role == "rate_cmd":
            pct = float(value)
            return 0.0 if pct <= 0.0 else round(max(LOWEST_FIRING_VALVE, input_to_valve(pct)), 1)
        if role == "sp_cmd":
            st = {**cls.SETTINGS, **(settings or {})}
            c = str(st["bas_temp_format"]).upper().startswith("C")
            return round(f_to_c(float(value)), 1) if c else float(value)
        return value

    # ---------------------------------------------------------------- construction
    def __init__(self, tag: str, cfg: Dict[str, Any], faults: Set[str], rng: Optional[random.Random] = None,
                 t_init: float = 70.0):
        self.tag = tag
        self.cfg = dict(cfg)
        self.faults = faults
        self.rng = rng or random.Random()
        self._init_core(cfg, t_init)
        st = self.settings_for(cfg)
        self.bms_type = self.check_mode(st["bms_type"])
        self.celsius = self._celsius(cfg)
        self.allow_system_disable = bool(st["allow_system_disable"])
        for k in self.PANEL_PARAMS:
            setattr(self, k, float(st[k]))
        self.av: Dict[str, float] = {k: float(self.cmd_default(k, cfg)) for k in self.cmd_keys()}
        self.comm_addr = int(cfg.get("mac", 1) or 1) & 0x7F
        self.bas_idle_s = 0.0
        self._offline_s = 0.0
        self.powered = True
        self.louver_ok = True
        self.gas_ok = True
        self.comm_ok = True
        self.switch_on = True              # the Edge's Enable / Disable switch
        self.seq = "standby"
        self.timer = 0.0
        self.retrying = False
        self.retry_until = 0.0             # run time before which a second flame loss is 23
        self.latched = 0                   # active "Fault, Reset" code
        self.auto_fault = 0                # active "Fault" code
        self.warnings: List[int] = []
        self.power_msg = False             # 25 Loss of Power shown after power returns
        self.valve = 0.0                   # actual air/fuel valve position %
        self.valve_in = 0.0                # Valve Position In (PID output / Direct Drive command)
        self.set_valve = 0.0
        self.active_sp = float(st["sh_sp"])
        self._i = 0.0
        self.flame_signal = 0.0
        self.run_hours = 0.0
        self.cycles = 0
        self._starts: deque = deque()
        self.clock = 0.0
        self.on_delay = 0.0
        self.pump_off = 0.0
        self.warmed = False                # first start after power-up runs the 2 minute warm-up
        self.block = 0.0                   # exhaust rise from a blocked exhaust
        self._dropout_in = self._next_dropout()
        self._hi_hold = False
        self.t_air = 70.0
        self.note = ""

    # ---------------------------------------------------------------- BAS side
    def bas_write(self, key: str, value: Any, seen: bool = True) -> None:
        if key not in self.cmd_keys():
            raise KeyError(f"{self.DISPLAY}: {key!r} is not a command object")
        if self.bas_value_ok(key, value):
            self.av[key] = float(value)
        if seen:
            self.bas_idle_s = 0.0

    def _f(self, key: str) -> float:
        """An AV setting in °F (converted from the BAS Temp Format)."""
        v = self.av[key]
        return c_to_f(v) if (self.celsius and key in TEMP_KEYS) else v

    @property
    def op_mode(self) -> int:
        return int(self.av["op_mode"])

    @property
    def bas_mode(self) -> bool:
        """Remote Setpt or Direct Drive, from the BAS."""
        return self.op_mode in (1, 2)

    @property
    def bas_lost(self) -> bool:
        return self.bas_mode and self.bas_idle_s + self._offline_s >= self.bas_timeout_s

    @property
    def bas_disabled(self) -> bool:
        return self.allow_system_disable and int(round(self.av["remote_disable"])) == 85

    # ---------------------------------------------------------------- the Edge's panel
    def panel(self, key: str) -> None:
        if key == "enable":
            self.switch_on = not self.switch_on
            if not self.switch_on:
                self._burner_off(post=True)
        elif key in ("clear", "reset"):
            self.power_msg = False
            if self.latched and not self._cause_present(self.latched):
                self.latched = 0
                self._to_standby()
        else:
            raise KeyError(key)

    def _cause_present(self, code: int) -> bool:
        f = self.faults
        return ((code == 8 and ("high_limit_trip" in f or self._hl_reading() >= 210.0))
                or (code == 9 and "lwco_trip" in f)
                or (code == 10 and ("gas_pressure" in f or not self.gas_ok))
                or (code == 13 and not self.louver_proven() and self.seq != "standby")
                or (code == 55 and self.exhaust_reading() >= EXHAUST_FAULT_F))

    def _next_dropout(self) -> float:
        return self.rng.uniform(120.0, 420.0)

    # ---------------------------------------------------------------- sensors and switches
    def flow_switch(self) -> bool:
        """The Remote Interlock (a flow switch on this site)."""
        if "flow_sw_open" in self.faults:
            return False
        if "flow_sw_stuck" in self.faults:
            return True
        return self.gpm >= self.min_flow

    def louver_proven(self) -> bool:
        """The Delayed Interlock (the louver end switch)."""
        return self.louver_ok and "louver_fail" not in self.faults

    def supply_reading(self) -> float:
        if "supply_sensor_open" in self.faults:
            return SENSOR_OPEN_F
        if "supply_sensor_short" in self.faults:
            return SENSOR_SHORT_F
        return self.t_hx

    def return_reading(self) -> float:
        if "return_sensor_open" in self.faults:
            return SENSOR_OPEN_F
        if "return_sensor_short" in self.faults:
            return SENSOR_SHORT_F
        return self.t_ret

    def exhaust_reading(self) -> float:
        return self.flue + self.block

    def _hl_reading(self) -> float:
        return self.t_hx + self.hot_spot

    # ---------------------------------------------------------------- demand
    def _pid(self, h: float, sp: float) -> float:
        """The Edge's own temperature PID on the outlet -> Valve Position In %."""
        kp = 100.0 / PB_F
        err = sp - self.supply_reading()
        self._i = _clamp(self._i + kp * err * INTEGRAL_RPM * h / 60.0, 0.0, 100.0)
        return _clamp(kp * err + self._i, 0.0, 100.0)

    def _demand(self, h: float) -> Optional[bool]:
        """Valve Position In and whether the unit should be firing.  None = a fault stops it."""
        firing = self.seq != "standby"
        if self.bas_lost:
            if int(self.av["failsafe_mode"]) == 1:
                sp = self.failsafe_sp
            else:
                self.valve_in = 0.0
                self.auto_fault = 39 if self.op_mode == 2 else 40
                return None
        elif self.bas_mode and int(self.av["remote_signal"]) != 3:
            self.valve_in = 0.0                    # (A) no analog / network signal wired on this site
            self.auto_fault = 39 if self.op_mode == 2 else 40
            return None
        elif self.op_mode == 2:                    # Direct Drive: the BAS writes the valve position
            cmd = self.av["direct_drive"]
            if cmd > 100.0:
                self.valve_in = 0.0
                self.auto_fault = 39               # "not present or out of range"
                return None
            self.valve_in = min(cmd, self.av["max_valve"])
            if firing:
                return self.valve_in > self.av["stop_level"]
            return self.valve_in >= self.av["start_level"]
        elif self.op_mode == 1:                    # Remote Setpt: the BAS writes the temperature
            sp = _clamp(self._f("remote_sp"), self._f("sp_lo"), self._f("sp_hi"))
        else:                                      # Constant Setpt (Combination / Outdoor Reset: A, as Constant)
            sp = _clamp(self._f("sh_sp"), self._f("sp_lo"), self._f("sp_hi"))
        self.active_sp = sp
        self.valve_in = min(self._pid(h, sp), self.av["max_valve"])
        out = self.supply_reading()
        if firing:
            return out <= sp + self.shutoff_delay_f
        return self.valve_in >= self.av["start_level"] and out < sp - self.demand_offset_f

    # ---------------------------------------------------------------- step
    def _to_standby(self) -> None:
        self.seq, self.timer, self.retrying = "standby", 0.0, False
        self.flame = False
        self.rate = 0.0
        self.valve = 0.0

    def _burner_off(self, post: bool = True) -> None:
        was_firing = self.seq in FIRING
        if was_firing:
            self.on_delay = self.av["on_delay_s"]
        if was_firing or self.seq in STARTING:
            self.pump_off = 60.0 * self.av["pump_off_delay"]
        self._to_standby()
        if post and was_firing and self.powered and self.av["post_purge_s"] > 0:
            self.seq, self.timer, self.valve = "postpurge", 0.0, 100.0

    def _latch(self, code: int) -> None:
        self._burner_off(post=True)
        self.latched = code

    def step(self, h: float, gpm: float, ewt: float, t_room: float = 75.0) -> float:
        """Advance h s with gpm entering at ewt. Returns the leaving water temperature."""
        f = self.faults
        self.gpm = max(0.0, gpm)
        self.t_ret = ewt
        self.t_air = t_room
        self.clock += h
        self._offline_s = 0.0 if self.comm_ok else self._offline_s + h
        self.on_delay = max(0.0, self.on_delay - h)
        self.pump_off = max(0.0, self.pump_off - h)
        while self._starts and self._starts[0] < self.clock - 86400.0:
            self._starts.popleft()
        self.note = ""
        self.auto_fault = 0
        self.block = (min(150.0, self.block + 0.25 * h) if "flue_blocked" in f and self.flame
                      else self.block * (0.5 ** (h / 2.0)))
        hl = self._core_hot_spot(h)
        if not self.powered:
            if self.seq != "standby" or self.flame:
                self._to_standby()
            self.power_msg = True
            self.warmed = False
            self.warnings = []
        else:
            self._powered_step(h, hl)
        self._core_hx(h, ewt, t_room)
        if self.flame:
            self.run_hours += h / 3600.0
        target = (25.0 if "flame_unstable" in f else 85.0) if self.flame else 0.0
        self.flame_signal += (target - self.flame_signal) * min(1.0, h / 2.0)
        if self.flame:
            self.flame_signal += self.rng.gauss(0.0, 0.3 if "flame_unstable" not in f else 4.0)
        self.flame_signal = _clamp(self.flame_signal, 0.0, 100.0)
        return self.t_hx

    def _powered_step(self, h: float, hl: float) -> None:
        f = self.faults
        out_f = self.supply_reading()
        # latched safeties that act whatever the demand
        if not self.latched:
            if "high_limit_trip" in f or hl >= 210.0:
                self._latch(8)                     # over-temperature limit switch, 210 °F
            elif "lwco_trip" in f:
                self._latch(9)
            elif self.exhaust_reading() >= EXHAUST_FAULT_F and self.seq in FIRING:
                self._latch(55)
        # warnings (keep running)
        w = []
        if "return_sensor_short" in f:
            w.append(56)
        elif "return_sensor_open" in f:
            w.append(57)
        if self.exhaust_reading() >= EXHAUST_WARN_F:
            w.append(54)
        if self.bas_disabled:
            w.append(98)
        if self.bas_mode and self.bas_idle_s + self._offline_s >= NO_BAS_WARNING_S:
            w.append(105)
        self.warnings = w
        # auto faults
        enabled = self.switch_on and not self.bas_disabled
        demand = self._demand(h) if enabled else False
        if out_f <= SENSOR_OPEN_F + 1 or out_f >= SENSOR_SHORT_F - 1:
            self.auto_fault = 42
        else:
            limit = self._f("temp_hi_limit")
            if out_f >= limit:
                self._hi_hold = True
            elif out_f < limit - HIGH_TEMP_RESTART_DROP_F:
                self._hi_hold = False
            if self._hi_hold and not self.auto_fault:
                self.auto_fault = 44
        if not self.auto_fault and demand and not self.flow_switch():
            self.auto_fault = 12                   # Remote Interlock open (only with a call for heat: A)
        if not self.auto_fault and len(self._starts) >= MAX_CYCLES_24H and self.seq == "standby":
            self.auto_fault = 71
        if self.latched or self.auto_fault or not enabled:
            if self.seq not in ("standby", "postpurge"):
                self._burner_off(post=True)
            self._post(h)
            self.set_valve = self.valve
            return
        self._sequence(h, bool(demand))
        self.set_valve = self.valve

    def _post(self, h: float) -> None:
        if self.seq == "postpurge":
            self.timer += h
            if self.timer >= self.av["post_purge_s"]:
                self._to_standby()

    def _sequence(self, h: float, call: bool) -> None:
        f = self.faults
        st = self.seq
        if st == "postpurge":
            self._post(h)
            return
        if st == "standby":
            if call and self.on_delay <= 0:
                self.seq, self.timer = "aux", 0.0
            return
        if not call and st not in ("fault_purge", "retry_pause"):
            self._burner_off(post=True)
            return
        self.timer += h
        if st == "aux":                                 # Auxiliary Delay, then the Delayed Interlock
            if self.timer >= self.av["aux_delay"]:
                if not self.louver_proven():
                    self._latch(13)
                    return
                self._next("purge", 100.0)
        elif st == "purge":
            self.valve = 100.0
            if not self.gas_ok or "gas_pressure" in f:
                self._latch(10)
                return
            if self.timer >= self.av["purge_s"]:
                self._next("clean", self.av["ign_position"])
        elif st == "clean":
            if self.timer >= SPARK_CLEAN_S:
                self._next("preign", self.av["ign_position"])
        elif st == "preign":
            if self.timer >= PRE_IGNITION_S:
                if "gas_valve" in f:
                    self._latch(20)
                    return
                self._next("trial", self.av["ign_position"])
        elif st == "trial":
            if "ignition_fail" not in f and self.timer >= FLAME_DETECT_S:
                if not self.flame:
                    self.flame = True
                    self.cycles += 1
                    self._starts.append(self.clock)
                self.rate = valve_to_input(self.valve) / 100.0
            if self.timer >= TRIAL_S:
                if not self.flame:
                    self._latch(22)                     # OMM-0145 section 5: no flame at ignition, no retry
                    return
                self._next("proven", self.valve)
            elif self.flame and self.timer >= FLAME_DETECT_S + FLAME_PROVEN_S:
                self._next("proven", self.valve)
        elif st in ("fault_purge", "retry_pause"):
            self.flame, self.rate = False, 0.0
            if st == "fault_purge" and self.timer >= FAULT_PURGE_S:
                self._next("retry_pause", 0.0)
            elif st == "retry_pause" and self.timer >= RETRY_PAUSE_S:
                self._next("purge", 100.0)
            return
        else:                                           # flame proven, low fire, warm-up, run
            if not self.louver_proven():
                self._latch(13)
                return
            if not self.gas_ok or "gas_pressure" in f:
                self._latch(10)
                return
            if st == "proven":                          # flame already seen for 2 s in the trial
                self.power_msg = False                  # 25 Loss of Power shows until the unit fires again
                self._next("lowfire", self.av["ign_position"])
            elif st == "lowfire" and self.timer >= self.av["low_fire_s"]:
                if self.warmed:
                    self._next("run", self.valve)
                else:
                    self._next("warmup", self.valve)
            elif st == "warmup" and self.timer >= WARMUP_S:
                self.warmed = True
                self._next("run", self.valve)
            elif st == "run":
                self.retrying = False
                target = _clamp(self.valve_in, self.av["stop_level"], self.av["max_valve"])
                self.valve += _clamp(target - self.valve, -VALVE_SLEW * h, VALVE_SLEW * h)
            self.rate = valve_to_input(self.valve) / 100.0
            if "flame_unstable" in f:
                self._dropout_in -= h
                if self._dropout_in <= 0:
                    self._dropout_in = self._next_dropout()
                    if self.clock < self.retry_until:
                        self._latch(23)
                        return
                    self.retry_until = self.clock + RETRY_WINDOW_S
                    self.flame, self.rate = False, 0.0
                    self.retrying = True
                    self.seq, self.timer, self.valve = "fault_purge", 0.0, 100.0
                    return

    def _next(self, seq: str, valve: float) -> None:
        self.seq, self.timer, self.valve = seq, 0.0, valve

    # ---------------------------------------------------------------- outputs
    @property
    def message_code(self) -> int:
        if not self.powered:
            return 0
        if self.latched:
            return self.latched
        if self.auto_fault:
            return self.auto_fault
        if not self.switch_on:
            return 1
        if self.power_msg:
            return 25
        if self.warnings:
            return self.warnings[0]
        if self.retrying and self.seq in ("purge", "clean", "preign", "trial"):
            return 49
        return SEQ_MSG[self.seq]

    @property
    def unit_status(self) -> int:
        if self.latched or self.auto_fault:
            return 5
        if not self.switch_on or self.bas_disabled:
            return 0
        if self.seq in ("standby", "postpurge"):
            return 1
        return 3 if self.bas_mode and not self.bas_lost else 4

    def status_text(self) -> str:
        if not self.powered:
            return "NO POWER"
        code = self.message_code
        if code in FAULT_RESET:
            return f"Fault, Reset: {code} {MESSAGE_CODES[code]}"
        if code in FAULT_AUTO and code != 25:
            return f"Fault: {code} {MESSAGE_CODES[code]}"
        txt = MESSAGE_CODES.get(code, str(code)) if code not in SEQ_MSG.values() else SEQ_TEXT[self.seq]
        if self.retrying and self.seq in ("purge", "clean", "preign", "trial"):
            txt = "Wait Ignition Retry"
        if self.seq in FIRING:
            txt += f" · valve {self.valve:.0f} % ({100 * self.rate:.0f} % input)"
        if self.warnings:
            txt += " · " + ", ".join(f"{w} {MESSAGE_CODES[w]}" for w in self.warnings)
        if self.bas_lost:
            txt += f" · BAS Comm Timeout: failsafe {'Constant Setpt' if int(self.av['failsafe_mode']) else 'Shutdown'}"
        return txt

    def _t(self, f: float) -> float:
        """°F -> the BAS Temp Format, 0.1 resolution."""
        return round(f_to_c(f) if self.celsius else f, 1)

    def points(self) -> Dict[str, Any]:
        p = self.powered
        firing = self.flame
        out = {k: (round(v, 1) if self.celsius and k in TEMP_KEYS else v) for k, v in self.av.items()}
        out.update({
            "msg_code": float(self.message_code) if p else 0.0,
            "unit_status": float(self.unit_status) if p else 0.0,
            "outlet": self._t(self.supply_reading()) if p else 0.0,
            "inlet": self._t(self.return_reading()) if p else 0.0,
            "air_inlet": self._t(self.t_air) if p else 0.0,
            "oat": 0.0,                                   # (A) no outdoor sensor connected
            "exhaust": self._t(max(50.0, self.exhaust_reading())) if p else 0.0,
            "ffwd": 0.0,                                  # (A) no feed-forward sensor connected
            "valve_pos": round(self.valve, 1) if p else 0.0,
            "o2": round(6.0 - 1.5 * self.rate, 2) if firing else (20.9 if p else 0.0),
            "run_cycles": float(self.cycles),
            "run_hours": float(int(self.run_hours)),
            "flame_strength": round(self.flame_signal, 0) if p else 0.0,
            "active_sp": self._t(self.active_sp if self.op_mode != 2 or self.bas_lost else self._f("sh_sp")) if p else 0.0,
            "pid_output": round(self.valve_in, 1) if p else 0.0,
            "set_valve": round(self.set_valve, 1) if p else 0.0,
            "comm_addr": float(self.comm_addr),
            "gas_press": round(4.9 * self.rate ** 2 + 0.6, 1) if firing else 0.0,
            "sw_version": 5.09,
            "fuel_type": 0.0,
            "unit_mode": 0.0,
        })
        return out

    def role(self, role: str, points: Optional[Dict[str, Any]] = None) -> Any:
        if role == "firing":
            return round(valve_to_input(self.valve), 1) if self.flame else 0.0
        if role == "flame":
            return bool(self.flame)
        if role == "supply_t":
            return round(self.supply_reading(), 1)
        if role == "return_t":
            return round(self.return_reading(), 1)
        if role == "alarm":
            return self.alarm
        if role == "flow_switch":
            return self.message_code != 12               # what the BAS can tell: Interlock Open
        if role == "local":
            return self.powered and self.unit_status == 4
        return super().role(role, points)

    # ---------------------------------------------------------------- interface
    @property
    def alarm(self) -> bool:
        return bool(self.powered and (self.latched or self.auto_fault))

    @property
    def pump_request(self) -> bool:
        return bool(self.powered and (self.seq != "standby" or self.pump_off > 0))

    def generic_state(self) -> str:
        if not self.powered:
            return "no_power"
        if self.latched:
            return "lockout"
        if self.auto_fault:
            return "alarm"
        if self.seq in STARTING:
            return "starting"
        if self.seq in FIRING:
            return "running"
        if self.seq == "postpurge":
            return "stopping"
        if self.bas_lost:
            return "local"
        return "off"

    def codes(self) -> List[str]:
        out = [f"MESSAGE {self.message_code} {MESSAGE_CODES.get(self.message_code, '')}",
               f"UNIT STATUS {self.unit_status} {UNIT_STATUS[self.unit_status]}"]
        if self.latched and self.auto_fault:
            out.append(f"FAULT {self.auto_fault} {MESSAGE_CODES[self.auto_fault]}")
        for w in self.warnings:
            if w != self.message_code:
                out.append(f"WARNING {w} {MESSAGE_CODES[w]}")
        return out

    def bms_in_use(self) -> str:
        """What the Edge is acting on right now (the logic of _demand)."""
        sig = int(self.av["remote_signal"])
        if not self.switch_on:
            return "disabled at the Edge (Enable key)"
        if self.bas_disabled:
            return "BAS disabled (Remote Disable Code 85)"
        if self.bas_lost:
            if int(self.av["failsafe_mode"]) == 1:
                return f"BAS TIMEOUT → failsafe setpoint {self.failsafe_sp:.0f} °F"
            return f"BAS TIMEOUT → off (fault {39 if self.op_mode == 2 else 40})"
        if self.bas_mode and sig != 3:
            return (f"no remote signal: Remote Signal is {REMOTE_SIGNALS.get(sig, sig)}, BAS needed "
                    f"(fault {39 if self.op_mode == 2 else 40})")
        if self.op_mode == 2:
            cmd = self.av["direct_drive"]
            if cmd > 100.0:
                return f"BAS valve {cmd:.0f} % out of range (fault 39)"
            return f"valve from the BAS: Net Direct Drive {cmd:.0f} %"
        if self.op_mode == 1:
            return f"setpoint from the BAS: Net Remote Setpt {self._f('remote_sp'):.0f} °F"
        return f"own setpoint {self._f('sh_sp'):.0f} °F (BAS commands ignored)"

    def view_fields(self) -> List[tuple]:
        mode = OP_MODES.get(self.op_mode, str(self.op_mode))
        sig = REMOTE_SIGNALS.get(int(self.av["remote_signal"]), "?")
        return [("Edge", self.bms_in_use()), ("Mode", f"{mode} / remote signal {sig}"), ("Valve", f"{self.valve:.0f} % (in {self.valve_in:.0f} %)"),
                ("Flame", f"{self.flame_signal:.0f} %"), ("Exhaust", f"{self.exhaust_reading():.0f} °F"),
                ("Eff.", f"{100.0 * self.eff:.1f} %"), ("Hours · cycles", f"{self.run_hours:.1f} · {self.cycles}")]


@register
class AercoBenchmarkModbus(AercoBenchmark):
    """The same boiler on its Modbus point list (OMM-0140 tables 5-1 / 5-2), Edge Modbus TCP."""

    MODEL = "aerco_bmk_modbus"
    DISPLAY = "AERCO Benchmark 4000 (Edge [i], Modbus)"
    SHORT = "AERCO BMK4000 (Modbus)"
    PROTOCOL = "modbus_tcp"
    INTEGRATION = "Edge Modbus point list (OMM-0140 tables 5-1 / 5-2)"
    OBJECTS = AERCO_MODBUS_OBJECTS
