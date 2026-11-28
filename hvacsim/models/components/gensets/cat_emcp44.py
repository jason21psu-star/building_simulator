"""
Caterpillar G3512 natural gas generator set with the EMCP 4.4 control, on its
native Modbus TCP port.  Built from the Caterpillar EMCP 4 SCADA Data Links
Application and Installation Guide (docs/CAT_EMCP4_DESIGN.md):

  * section 4: addressing (decimal addresses from 1; PDU addressing adds 40,000;
    on the wire address - 1), function codes 3 / 6 / 16, data interpretation,
    security (five levels, the 30 s SCADA access timeout)
  * section 5: start / stop control, event monitoring (event log, Reset Event)
  * section 6: exception responses, data outside its range
  * Appendix A: register data, scaling and offsets

The registers are served at 40000 + the guide's address, so a client that
numbers holding registers 4xxxx reads Engine rpm (203) as 40203.

The EMCP 4 operation manual (start / crank / cooldown setpoints) and the
Diagnostic Trouble Code list were not provided: values from those are (A).
"""

from __future__ import annotations

import datetime as _dt
import math
import random
import struct
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ..vendor import register
from .base import GeneratorSet
from .core import RATED_RPM

PDU = 40000                            # PDU addressing: 40000 + the guide's address

# Automatic Start/Stop State (206)
INIT, PRE_CRANK, STARTING, RUNNING, PRE_COOLDOWN, COOLDOWN, STOPPING, STOPPED, IDLING = range(9)
STATE_TEXT = {0: "INIT", 1: "PRE_CRANK", 2: "STARTING", 3: "RUNNING", 4: "PRE_COOLDOWN", 5: "COOLDOWN",
              6: "STOPPING", 7: "STOPPED", 8: "IDLING"}
# Engine Control Switch (301 / 302)
ECS_STOP, ECS_AUTO, ECS_RUN = 0, 1, 2
ECS_TEXT = {0: "STOP", 1: "AUTO", 2: "RUN"}
NO_ACCESS = 0xFFFF                     # Current Security Level (732) with no access


def spn_fmi(spn: int, fmi: int) -> int:
    """Reset Event (1048) / log entry SPN-FMI word: bits 23:5 SPN, bits 4:0 FMI."""
    return (int(spn) << 5) | (int(fmi) & 0x1F)


def split_spn_fmi(v: int) -> Tuple[int, int]:
    return (int(v) >> 5) & 0x7FFFF, int(v) & 0x1F


# ---------------------------------------------------------------- events (J1939 SPN / FMI)
# key -> (SPN, FMI, shutdown?, text, Alarm Group 3 (column, bit) or None)
# Standard J1939 SPNs; (A) where marked in the docs (DTC list not provided).
SD, WN = True, False
EVENTS: Dict[str, Tuple[int, int, bool, str, Optional[Tuple[int, int]]]] = {
    "estop": (970, 31, SD, "Emergency Stop Shutdown", (1, 0)),                       # (A) SPN
    "overcrank": (1664, 31, SD, "Engine Failure to Start (Overcrank) Shutdown", (1, 1)),  # (A) SPN
    "high_coolant_sd": (110, 0, SD, "High Coolant Temperature Shutdown", (1, 2)),
    "low_oil_sd": (100, 1, SD, "Low Oil Pressure Shutdown", (1, 4)),
    "overspeed": (190, 0, SD, "Engine Overspeed Shutdown", (1, 5)),
    "low_gas_sd": (1390, 1, SD, "Low Gas Pressure Shutdown", (1, 7)),                # (A) SPN
    "high_ac_volts": (2440, 0, SD, "Generator Overvoltage Shutdown", None),           # (A)
    "low_ac_volts": (2440, 1, SD, "Generator Undervoltage Shutdown", None),           # (A)
    "overcurrent": (2448, 0, SD, "Generator Overcurrent Shutdown", None),             # (A)
    "underfrequency": (2436, 1, SD, "Generator Underfrequency Shutdown", None),       # (A) FMI
    "high_coolant_warn": (110, 15, WN, "High Coolant Temperature Warning", (2, 2)),
    "low_oil_warn": (100, 17, WN, "Low Oil Pressure Warning", (2, 4)),
    "low_gas_warn": (1390, 17, WN, "Low Gas Pressure Warning", (2, 7)),              # (A) SPN
    "low_batt": (168, 18, WN, "Low Battery Voltage Warning", (2, 10)),
    "low_crank_v": (168, 17, WN, "Low Cranking Voltage Warning", (2, 11)),           # (A) FMI
    "charger_fail": (520192, 31, WN, "Battery Charger AC Failure", (2, 12)),         # (A) proprietary SPN
    "overload": (2452, 15, WN, "Generator Real Power High Warning", None),           # (A)
    "cb_fail_to_close": (3545, 7, WN, "Generator Breaker Failure to Close", None),    # (A)
    "fail_to_sync": (520193, 31, WN, "Generator Synchronization Timeout", None),     # (A) proprietary SPN
}
BY_CODE = {spn_fmi(e[0], e[1]): k for k, e in EVENTS.items()}

# engine events (shared core) and plant events (paralleling) -> EMCP events
EVENT_KEY = {"pre_high_coolant": "high_coolant_warn", "high_coolant_shutdown": "high_coolant_sd",
             "low_oil_warning": "low_oil_warn", "low_oil_shutdown": "low_oil_sd", "high_ac_volts": "high_ac_volts",
             "low_ac_volts": "low_ac_volts", "overcurrent": "overcurrent", "overload": "overload",
             "underfrequency": "underfrequency", "cb_fail_to_close": "cb_fail_to_close",
             "fail_to_sync": "fail_to_sync"}
EVENT_CODES = {name: spn_fmi(*EVENTS[k][:2]) for name, k in EVENT_KEY.items()}

CAT_FAULTS = {
    "fail_to_crank": "starter does not turn the engine (1664-31 overcrank after 3 cycles)",
    "fail_to_start": "cranks, will not fire (1664-31 overcrank after 3 cycles)",
    "high_coolant": "high coolant temperature (110-15 warning, 110-0 shutdown)",
    "low_oil": "low oil pressure (100-17 warning, 100-1 shutdown)",
    "overspeed": "overspeed on start (190-0)",
    "high_ac_volts": "generator overvoltage (2440-0)",
    "low_ac_volts": "generator undervoltage (2440-1)",
    "high_current": "generator overcurrent (2448-0)",
    "low_battery": "low battery voltage (168-18)",
    "weak_battery": "weak battery: slow crank (168-17 low cranking voltage)",
    "low_gas": "low gas pressure: warning running (1390-17), shutdown on a start (1390-1)",
    "fail_to_sync": "fails to synchronize (sync timeout)",
    "cb_fail_close": "generator breaker fails to close",
    "charger_fail": "battery charger AC failure",
    "comm_loss": "EMCP Modbus TCP port stops answering (no response)",
}

# ---------------------------------------------------------------- register data (Appendix A)
# address -> (R / W, length, name, key, units)
REGS: Dict[int, Tuple[str, int, str, str, Optional[str]]] = {
    100: ("R", 1, "Generator Average Line-Line AC RMS Voltage", "v_ll", "volts"),
    101: ("R", 1, "Generator Average AC RMS Current", "amps", "amperes"),
    102: ("R", 1, "Generator Average AC RMS Frequency", "hz", "hertz"),
    103: ("R", 1, "Generator Overall Power Factor", "pf", None),
    104: ("R", 1, "Generator Overall Power Factor Lagging", "pf_lag", None),
    105: ("R", 1, "Generator Total Percent kW", "pct_kw", "percent"),
    106: ("R", 2, "Generator Total Real Power", "watts", "watts"),
    108: ("R", 1, "Generator Phase A Line-Line AC RMS Voltage", "v_ab", "volts"),
    109: ("R", 1, "Generator Phase B Line-Line AC RMS Voltage", "v_bc", "volts"),
    110: ("R", 1, "Generator Phase C Line-Line AC RMS Voltage", "v_ca", "volts"),
    111: ("R", 1, "Generator Phase A AC RMS Current", "i_a", "amperes"),
    112: ("R", 1, "Generator Phase B AC RMS Current", "i_b", "amperes"),
    113: ("R", 1, "Generator Phase C AC RMS Current", "i_c", "amperes"),
    114: ("R", 1, "Generator Phase A Line-Neutral AC RMS Voltage", "v_an", "volts"),
    115: ("R", 1, "Generator Phase B Line-Neutral AC RMS Voltage", "v_bn", "volts"),
    116: ("R", 1, "Generator Phase C Line-Neutral AC RMS Voltage", "v_cn", "volts"),
    138: ("R", 2, "Generator Total Apparent Power", "va", None),
    141: ("R", 2, "Generator Total Reactive Power", "var", None),
    144: ("R", 2, "Generator Total Real Energy Exported", "kwh", "kilowattHours"),
    148: ("R", 1, "Generator Average Line-Neutral AC RMS Voltage", "v_ln", "volts"),
    199: ("R", 1, "Engine Oil Temperature", "oil_temp", "degreesCelsius"),
    200: ("R", 1, "Engine Oil Pressure", "oil", "kilopascals"),
    201: ("R", 1, "Engine Coolant Temperature", "coolant", "degreesCelsius"),
    202: ("R", 1, "Battery Voltage", "battery", "volts"),
    203: ("R", 1, "Engine rpm", "rpm", "revolutionsPerMinute"),
    204: ("R", 2, "Engine Operating Hours", "hours", "hours"),
    206: ("R", 1, "Automatic Start/Stop State", "start_stop_state", None),
    213: ("R", 2, "Number of Crank Attempts", "crank_attempts", None),
    215: ("R", 2, "Number of Successful Starts", "successful_starts", None),
    300: ("W", 1, "Bypass Cooldown", "bypass_cooldown", None),
    301: ("R", 1, "Engine Control Switch Position", "ecs", None),
    302: ("W", 1, "Engine Control Switch Command", "ecs_cmd", None),
    304: ("W", 1, "Acknowledge All Events Command", "ack_all", None),
    307: ("R", 1, "Auto Start/Stop Fuel Control Enabled", "fuel_enabled", None),
    310: ("W", 1, "Key Press", "key_press", None),
    334: ("R", 1, "System Event Count", "event_count", None),
    335: ("R", 1, "System Event Lamp Status", "lamp", None),
    342: ("R", 1, "Alarm Group 1 Column 1", "ag1_1", None),
    343: ("R", 1, "Alarm Group 1 Column 2", "ag1_2", None),
    344: ("R", 1, "Alarm Group 1 Horn", "ag1_h", None),
    346: ("R", 1, "Alarm Group 2 Column 1", "ag2_1", None),
    347: ("R", 1, "Alarm Group 2 Column 2", "ag2_2", None),
    348: ("R", 1, "Alarm Group 2 Horn", "ag2_h", None),
    350: ("R", 1, "Alarm Group 3 Column 1", "ag3_1", None),
    351: ("R", 1, "Alarm Group 3 Column 2", "ag3_2", None),
    352: ("R", 1, "Alarm Group 3 Horn", "ag3_h", None),
    354: ("R", 1, "Alarm Group 4 Column 1", "ag4_1", None),
    355: ("R", 1, "Alarm Group 4 Column 2", "ag4_2", None),
    356: ("R", 1, "Alarm Group 4 Horn", "ag4_h", None),
    612: ("R", 1, "Dedicated Digital Input #1 (E-Stop) Active Status", "estop_in", None),
    613: ("R", 1, "Dedicated Digital Input #2 (Initiate Command) Active Status", "initiate_in", None),
    700: ("W", 8, "Write Access Password", "password", None),
    732: ("R", 1, "Current Security Level", "security_level", None),
    733: ("W", 1, "Set Security Level", "set_security_level", None),
    1048: ("W", 2, "Reset Event", "reset_event", None),
    1054: ("R", 1, "Cooldown Duration Remaining", "cooldown_left", "seconds"),
    1055: ("W", 1, "Remote Initiate Command", "remote_initiate", None),
    1056: ("W", 1, "Emergency Stop Command", "estop_cmd", None),
    1065: ("R", 1, "Generator Circuit Breaker Status", "cb_status", None),
    1067: ("R", 1, "Generator Frequency within Limits", "hz_ok", None),
    1068: ("R", 1, "Generator Voltage within Limits", "v_ok", None),
    1069: ("R", 1, "Bus Voltage within Limits", "bus_v_ok", None),
    1070: ("R", 1, "Bus Live Status", "bus_live", None),
    1090: ("R", 1, "Genset Control Online", "control_online", None),
    1111: ("R", 1, "Dead Bus Arbitration State", "dba_state", None),
    1120: ("R", 1, "Load Sense Load Demand State", "lsld_state", None),
    1129: ("R", 1, "Load Shed Command Active Status", "load_shed", None),
    1130: ("W", 1, "Load Shed Command Reset", "load_shed_reset", None),
    1142: ("R", 1, "RS-485 SCADA Data Link Status", "rs485_link", None),
    1143: ("R", 1, "TCP/IP SCADA Data Link Status", "tcp_link", None),
}
LOG_BASE, LOG_ENTRIES, LOG_LEN = 1500, 40, 14
for _n in range(LOG_ENTRIES):
    REGS[LOG_BASE + LOG_LEN * _n] = ("R", LOG_LEN, f"Module Event Log Entry {_n + 1}", f"log{_n + 1}", None)
# guide registers in these spans that the model does not compute read as "not available" (section 6.3)
AVAILABLE_SPANS = [(100, 148), (198, 216)]
WRITE_LEVEL = {1048: 1}                  # Reset Event needs security level 1 (Appendix A)
WRITE_VALUES = {300: (0, 1), 302: (0, 2), 304: (0, 1), 1055: (0, 1), 1056: (0, 1), 1130: (0, 1), 733: (0, 3),
                310: (0, 0xFFFF)}
MAX_READ, MAX_WRITE = 125, 123


def _cells(kind: str) -> Dict[int, int]:
    """Every address of the given kind -> the start address of its register."""
    out = {}
    for a, (k, n, *_r) in REGS.items():
        if k == kind:
            for i in range(n):
                out[a + i] = a
    return out


READABLE = _cells("R")
for lo, hi in AVAILABLE_SPANS:
    for a in range(lo, hi + 1):
        READABLE.setdefault(a, a)
WRITABLE = _cells("W")
DEFINED = set(READABLE) | set(WRITABLE)

# integration list (holding registers at their PDU address)
CAT_OBJECTS: List[Tuple] = [("holding-register", PDU + a, name, key, units, "cmd" if k == "W" else None)
                            for a, (k, n, name, key, units) in sorted(REGS.items())]

# J1939-style scaling (Appendix A): register = (value - offset) / resolution
def _enc(v: float, res: float, off: float = 0.0, n: int = 1) -> List[int]:
    raw = int(round((float(v) - off) / res))
    raw = max(0, min(0xFFFFFFFF if n == 2 else 0xFAFF, raw))
    return [raw >> 16, raw & 0xFFFF] if n == 2 else [raw]


def _dec(regs: List[int], res: float, off: float = 0.0) -> float:
    raw = regs[0] if len(regs) == 1 else (regs[0] << 16) | regs[1]
    return raw * res + off


SCALE = {  # key -> (resolution, offset)
    "hz": (1.0 / 128.0, 0.0), "pf": (1.0 / 16384.0, -1.0), "pct_kw": (0.0078125, -251.0),
    "watts": (1.0, -2.0e9), "va": (1.0, -2.0e9), "var": (1.0, -2.0e9), "oil_temp": (0.03125, -273.0),
    "oil": (0.125, 0.0), "coolant": (0.03125, -273.0), "battery": (0.05, 0.0), "rpm": (0.125, 0.0),
    "hours": (0.05, 0.0),
}

# timings (A: EMCP 4 setpoint defaults; the operation manual was not provided)
CRANK_S, REST_S, CYCLES = 10.0, 10.0, 3
FIRE_AFTER_S = 3.0
RAMP_S = 6.0
COOLDOWN_S = 300.0
PRE_COOLDOWN_S = 1.0
SCADA_TIMEOUT_S = 30.0                   # section 4.4
LOW_CRANK_V = 18.0                       # (A) low cranking voltage warning


def decode_log_entry(r: List[int]) -> Dict[str, Any]:
    """One 14-register Module Event Log Entry (section 5.7), lowest address first."""
    if all(x == 0xFFFF for x in r):
        return {"status": "unavailable"}
    code = (r[1] << 16) | r[2]
    spn, fmi = split_spn_fmi(code)
    status = {0b0000: "inactive", 0b0100: "active", 0b0101: "present", 0b1111: "unavailable"}.get((r[3] >> 8) & 0xF, "?")
    return {"index": r[0], "spn": spn, "fmi": fmi, "code": code, "status": status, "count": r[3] & 0xFF,
            "first_hours": ((r[4] << 16) | r[5]) * 0.05, "last_hours": ((r[6] << 16) | r[7]) * 0.05}


def _timestamp(t: _dt.datetime) -> List[int]:
    """Bytes 5..0 (year, day, month, hour, minute, second) in three registers (section 5.7)."""
    b = [max(0, min(250, t.year - 1985)), max(0, min(250, int((t.day - 0.75) / 0.25))), t.month, t.hour, t.minute,
         int(t.second * 4)]
    return [(b[0] << 8) | b[1], (b[2] << 8) | b[3], (b[4] << 8) | b[5]]


@register
class CatEmcp44(GeneratorSet):
    MODEL = "cat_emcp44"
    MAKE = "Caterpillar"
    DISPLAY = "Caterpillar G3512 (EMCP 4.4)"
    SHORT = "Cat EMCP 4.4"
    PROTOCOL = "modbus_tcp"
    INTEGRATION = "EMCP 4 SCADA Data Links (native Modbus TCP)"
    OBJECTS = CAT_OBJECTS
    NATIVE_MODBUS = True                 # no gateway: offline = no response; its own limits and exception codes
    CONTIGUOUS_BLOCK = False             # reads across undefined addresses: exception 01
    RESET_NEEDS_STOP = True              # (A) shutdowns reset with the ECS in STOP
    ROLES = {"remote_start": "remote_initiate", "fault_reset": "reset_event", "running": "ag3_2",
             "at_rated": "start_stop_state", "kw": "watts", "hz": "hz", "volts": "v_ll", "shutdown": "lamp",
             "warning": "lamp", "in_auto": "ecs", "fault_code": "log1"}
    PANEL = ["stop", "auto", "run", "reset", "ack"]
    PANEL_LABELS = {"stop": "Stop", "auto": "Auto", "run": "Run", "reset": "Reset", "ack": "Acknowledge"}
    SETTINGS = {"scada_password": "", "crank_s": CRANK_S, "rest_s": REST_S, "crank_cycles": float(CYCLES),
                "cooldown_s": COOLDOWN_S}
    FAULTS = CAT_FAULTS
    EVENT_CODES = EVENT_CODES
    CODE_TABLES = {"event": {spn_fmi(e[0], e[1]): e[3] for e in EVENTS.values()}, "sequence": STATE_TEXT,
                   "switch": ECS_TEXT}

    def __init__(self, tag: str, cfg: Dict[str, Any], faults: Set[str], rng: Optional[random.Random] = None):
        self.tag = tag
        self._init_core(cfg)
        self.faults = faults
        self.rng = rng or random.Random()
        st = self.settings_for(cfg)
        pw = str(st["scada_password"] or "").strip()
        if pw and (not pw.isdigit() or len(pw) > 8):
            raise ValueError(f"{tag}: scada_password must be up to 8 digits")
        self.scada_password = pw
        self.crank_s, self.rest_s = float(st["crank_s"]), float(st["rest_s"])
        self.cycles_max, self.cooldown_s = int(st["crank_cycles"]), float(st["cooldown_s"])
        self.comm_ok = True
        self.ecs = ECS_AUTO
        self.remote_initiate = 0
        self.estop_cmd = 0
        self.master_call = False
        self.load_demand_stopped = False
        self.load_shed_in = False            # the plant's shed signal (set each step)
        self.load_shed = False               # Load Shed Command Active (1129), latched until 1130
        self.cb_closed = False
        self.bus_live = False
        self.state = INIT
        self.timer = 0.0
        self.attempt = 0
        self.fired = False
        self.starts = 0                      # crank attempts (213)
        self.successful = 0                  # successful starts (215)
        self.kwh = 0.0
        self.log: List[Dict[str, Any]] = []  # event log, most recent first
        self.wall: Optional[_dt.datetime] = None
        self._clock = 0.0
        self.security = 2 if not pw else NO_ACCESS
        self._last_request = None
        self.now: Callable[[], float] = time.monotonic      # real time (the SCADA access timeout)

    # ------------------------------------------------------------ events
    def _entry(self, key: str) -> Optional[Dict[str, Any]]:
        return next((e for e in self.log if e["key"] == key), None)

    def _ts(self) -> _dt.datetime:
        return self.wall or (_dt.datetime(2026, 1, 1) + _dt.timedelta(seconds=self._clock))

    def _raise(self, key: str) -> None:
        e = self._entry(key)
        hours = self.run_s / 3600.0
        if e is not None and e["status"] == "active":
            return
        if e is None:
            e = {"key": key, "count": 0, "first_h": hours, "first_ts": self._ts()}
            self.log.insert(0, e)
            del self.log[LOG_ENTRIES:]
        else:
            self.log.remove(e)
            self.log.insert(0, e)
        e.update(status="active", count=min(255, e["count"] + 1), last_h=hours, last_ts=self._ts(), acked=False)
        if EVENTS[key][2] == SD:
            self.cb_closed = False
            if self.state not in (STOPPED, INIT, STOPPING):
                self.state, self.timer = STOPPING, 0.0

    def _condition_gone(self, key: str) -> None:
        """The cause has gone: a shutdown stays Present (latched); a warning becomes Inactive."""
        e = self._entry(key)
        if e is not None and e["status"] == "active":
            e["status"] = "present" if EVENTS[key][2] == SD else "inactive"

    def _cause(self, key: str) -> bool:
        f = self.faults
        return {"estop": bool(self.estop_cmd), "low_gas_sd": "low_gas" in f, "low_batt": "low_battery" in f,
                "charger_fail": "charger_fail" in f, "low_crank_v": "weak_battery" in f,
                "low_gas_warn": "low_gas" in f and self.running, "cb_fail_to_close": "cb_fail_close" in f,
                "fail_to_sync": "fail_to_sync" in f, "high_coolant_warn": self.coolant_c >= 98.0 and self.running,
                "low_oil_warn": "low_oil" in f and self.running}.get(key, False)

    def _active(self, key: str) -> bool:
        e = self._entry(key)
        return e is not None and e["status"] in ("active", "present")

    def _event(self, name: str) -> None:
        self._raise(EVENT_KEY[name])

    def _event_clear(self, name: str) -> None:
        self._condition_gone(EVENT_KEY[name])

    def _event_active(self, name: str) -> bool:
        return self._active(EVENT_KEY[name])

    plant_event = _event
    plant_event_clear = _event_clear
    plant_event_active = _event_active

    @property
    def shutdown(self) -> bool:
        return any(e["status"] in ("active", "present") and EVENTS[e["key"]][2] == SD for e in self.log)

    def reset_event(self, code: int) -> bool:
        """Reset Event (1048): the event's SPN / FMI, once its condition has gone, ECS in STOP (A)."""
        key = BY_CODE.get(int(code))
        if key is None or self.ecs != ECS_STOP:
            return False
        e = self._entry(key)
        if e is None or e["status"] == "inactive":
            return False
        if self._cause(key):
            return False
        e["status"] = "inactive"
        return True

    def fault_reset(self) -> bool:
        """Every latched event whose condition has gone (the display Reset key); ECS in STOP (A)."""
        if self.ecs != ECS_STOP:
            return False
        for e in self.log:
            if e["status"] in ("active", "present") and not self._cause(e["key"]):
                e["status"] = "inactive"
        self.attempt = 0
        return True

    # ------------------------------------------------------------ commands
    @property
    def start_request(self) -> bool:
        if self.shutdown or self.estop_cmd:
            return False
        if self.ecs == ECS_RUN:
            return True
        return self.ecs == ECS_AUTO and (bool(self.remote_initiate) or bool(self.master_call))

    @property
    def in_auto(self) -> bool:
        return self.ecs == ECS_AUTO

    @property
    def at_rated(self) -> bool:
        return self.state == RUNNING and not self.shutdown

    def capacity(self) -> float:
        return self.kw_rating

    def set_ecs(self, pos: int) -> None:
        if int(pos) != self.ecs:
            self._ecs_acked = False
        self.ecs = int(pos)

    # ------------------------------------------------------------ step
    def step(self, h: float, t_amb: float, bus_f: Optional[float]) -> None:
        f = self.faults
        self._clock += h
        self.bus_live = bus_f is not None
        if self.load_shed_in:
            self.load_shed = True
        # warnings and the E-stop follow their condition
        for key in ("low_batt", "charger_fail", "estop"):
            if self._cause(key):
                self._raise(key)
            else:
                self._condition_gone(key)
        if self.running and "low_gas" in f:
            self._raise("low_gas_warn")
        for key in ("low_gas_warn", "low_crank_v"):
            if not self._cause(key) and self._active(key):
                self._condition_gone(key)
        req = self.start_request
        st = self.state
        if st == INIT:
            self.timer += h
            if self.timer >= 2.0:                         # (A) control power-up
                st, self.timer = STOPPED, 0.0
        elif st == STOPPED:
            self.attempt = 0
            if req:
                st, self.timer = PRE_CRANK, 0.0
        elif st == PRE_CRANK:
            if not req:
                st = STOPPED
            elif "low_gas" in f:
                self._raise("low_gas_sd")                 # no gas pressure for a start
                st = STOPPED
            else:
                st, self.timer, self.attempt, self.fired = STARTING, 0.0, 1, False
                self.starts += 1
        elif st == STARTING:
            self.timer += h
            if not req:
                st, self.timer = STOPPING, 0.0
            elif self.fired:                               # accelerating to rated
                if self.timer >= RAMP_S:
                    if "overspeed" in f:
                        self.rpm = 2150.0
                        self._raise("overspeed")
                        st = STOPPING
                    else:
                        st, self.timer = RUNNING, 0.0
                        self.successful += 1
            elif self.attempt > 0 and self.timer <= self.crank_s:     # cranking
                if "weak_battery" in f and self.batt_v < LOW_CRANK_V:
                    self._raise("low_crank_v")
                fire_after = FIRE_AFTER_S * (2.5 if "weak_battery" in f else 1.0)
                fails = ("fail_to_start" in f or "fail_to_crank" in f
                         or ("weak_battery" in f and self.attempt == 1))
                if not fails and self.timer >= fire_after:
                    self.fired, self.timer = True, 0.0
            elif self.attempt > 0:                         # crank cycle over
                if self.attempt >= self.cycles_max:
                    self._raise("overcrank")
                    st = STOPPING
                else:
                    self.attempt, self.timer = -self.attempt, 0.0      # rest
            elif self.timer >= self.rest_s:
                self.attempt, self.timer = 1 - self.attempt, 0.0       # next crank cycle
                self.starts += 1
        elif st == RUNNING:
            if not req:
                st, self.timer = PRE_COOLDOWN, 0.0
                self.cb_closed = False
        elif st == PRE_COOLDOWN:
            self.timer += h
            self.cb_closed = False
            if req:
                st = RUNNING
            elif self.timer >= PRE_COOLDOWN_S:
                st, self.timer = COOLDOWN, 0.0
        elif st == COOLDOWN:
            self.timer += h
            self.cb_closed = False
            if req:
                st = RUNNING
            elif self.timer >= self.cooldown_s:
                st, self.timer = STOPPING, 0.0
        elif st == STOPPING:
            self.cb_closed = False
            if self.rpm < 50.0:
                st, self.timer = STOPPED, 0.0
        if self.shutdown or self.estop_cmd:
            self.cb_closed = False
            if st not in (STOPPED, INIT, STOPPING):
                st, self.timer = STOPPING, 0.0
        self.state = st
        # ---- engine physics (shared core) ----
        if st == STARTING:
            phase = "ramp" if self.fired else ("crank" if self.attempt > 0 else "stop")
        else:
            phase = {RUNNING: "rated", PRE_COOLDOWN: "cooldown", COOLDOWN: "cooldown"}.get(st, "stop")
        self._core_engine(h, t_amb, bus_f, phase, self.timer / RAMP_S if phase == "ramp" else 0.0)
        if self.cb_closed:
            self.kwh += max(0.0, self.kw) * h / 3600.0

    # ------------------------------------------------------------ status
    def _lamp(self) -> int:
        red = any(e["status"] in ("active", "present") and EVENTS[e["key"]][2] == SD for e in self.log)
        amber = any(e["status"] in ("active", "present") and EVENTS[e["key"]][2] == WN for e in self.log)
        return (1 if red else 0) | (4 if amber else 0)

    def _alarm_group3(self) -> Tuple[int, int, int]:
        c1 = c2 = horn = 0
        for e in self.log:
            loc = EVENTS[e["key"]][4]
            if loc and e["status"] in ("active", "present"):
                if loc[0] == 1:
                    c1 |= 1 << loc[1]
                else:
                    c2 |= 1 << loc[1]
                    if not e.get("acked"):
                        horn |= 1 << loc[1]
        if self.running:
            c2 |= 1 << 14                                   # engine running condition
        if self.cb_closed and self.kw > 1.0:
            c2 |= 1 << 13                                   # EPS supplying load
        if self.ecs != ECS_AUTO:
            c2 |= 1 << 8                                    # ECS not in Auto
            if not getattr(self, "_ecs_acked", False):
                horn |= 1 << 8
        return c1, c2, horn

    def _dba_state(self) -> int:
        if self.cb_closed:
            return 13                                       # BRKR CLOSED
        if self.bus_live:
            return 12                                       # LIVE BUS
        if self.at_rated and self.start_request:
            return 5                                        # CLOSE GRANTED
        return 1                                            # DBA ENABLED

    def modbus_registers(self, pf: float) -> Dict[int, int]:
        """The register image, by PDU address (40000 + the guide's address)."""
        kw = self.kw if self.cb_closed else 0.0
        kvar = self.kvar if self.cb_closed else 0.0
        kva = math.hypot(kw, kvar)
        v = self.volts
        amps = kva * 1000.0 / (math.sqrt(3.0) * v) if v > 50 else 0.0
        self.amps = amps
        run = self.running
        vals: Dict[str, List[int]] = {
            "v_ll": [int(round(v))], "amps": [int(round(amps))], "hz": _enc(self.freq, *SCALE["hz"]),
            "pf": _enc(pf if kva > 1 else 1.0, *SCALE["pf"]), "pf_lag": [1],
            "pct_kw": _enc(100.0 * kw / self.kw_rating, *SCALE["pct_kw"]),
            "watts": _enc(kw * 1000.0, *SCALE["watts"], n=2), "va": _enc(kva * 1000.0, *SCALE["va"], n=2),
            "var": _enc(kvar * 1000.0, *SCALE["var"], n=2), "kwh": _enc(self.kwh, 1.0, n=2),
            "v_ln": [int(round(v / math.sqrt(3.0)))],
            "oil_temp": _enc(self.coolant_c + 8.0 if run else self.coolant_c, *SCALE["oil_temp"]),
            "oil": _enc(self.oil_kpa, *SCALE["oil"]), "coolant": _enc(self.coolant_c, *SCALE["coolant"]),
            "battery": _enc(self.batt_v, *SCALE["battery"]), "rpm": _enc(self.rpm, *SCALE["rpm"]),
            "hours": _enc(self.run_s / 3600.0, *SCALE["hours"], n=2),
            "start_stop_state": [self.state], "crank_attempts": _enc(self.starts, 1.0, n=2),
            "successful_starts": _enc(self.successful, 1.0, n=2), "ecs": [self.ecs],
            "fuel_enabled": [1 if self.state in (STARTING, RUNNING, PRE_COOLDOWN, COOLDOWN) else 0],
            "event_count": [sum(1 for e in self.log if e["status"] in ("active", "present"))],
            "lamp": [self._lamp()], "estop_in": [0], "initiate_in": [0],
            "security_level": [self.security],
            "cooldown_left": [int(max(0.0, self.cooldown_s - self.timer)) if self.state == COOLDOWN else 0],
            "cb_status": [2 if self.shutdown else (1 if self.cb_closed else 0)],
            "hz_ok": [1 if run and 57.0 <= self.freq <= 63.0 else 0],
            "v_ok": [1 if run and 0.9 * self.volts_rated <= v <= 1.1 * self.volts_rated else 0],
            "bus_v_ok": [1 if self.bus_live else 0], "bus_live": [1 if self.bus_live else 0],
            "control_online": [1], "dba_state": [self._dba_state()],
            "lsld_state": [7 if self.load_demand_stopped else (2 if self.cb_closed else 0)],
            "load_shed": [1 if self.load_shed else 0], "rs485_link": [3], "tcp_link": [0],
        }
        for i, k in enumerate(("v_ab", "v_bc", "v_ca")):
            vals[k] = [int(round(v))]
        for k in ("i_a", "i_b", "i_c"):
            vals[k] = [int(round(amps))]
        for k in ("v_an", "v_bn", "v_cn"):
            vals[k] = [int(round(v / math.sqrt(3.0)))]
        c1, c2, horn = self._alarm_group3()
        vals.update(ag3_1=[c1], ag3_2=[c2], ag3_h=[horn])
        for n in range(LOG_ENTRIES):
            vals[f"log{n + 1}"] = self._log_regs(n)
        out: Dict[int, int] = {}
        for lo, hi in AVAILABLE_SPANS:
            for a in range(lo, hi + 1):
                out[PDU + a] = 0xFFFF                       # not available (section 6.3)
        for a, (_k, n, _name, key, _u) in REGS.items():
            words = vals.get(key, [0] * n)
            for i in range(n):
                out[PDU + a + i] = int(words[i] if i < len(words) else 0) & 0xFFFF
        return out

    def _log_regs(self, n: int) -> List[int]:
        if n >= len(self.log):
            return [0xFFFF] * LOG_LEN
        e = self.log[n]
        spn, fmi = EVENTS[e["key"]][:2]
        code = spn_fmi(spn, fmi)
        status = {"inactive": 0b0000, "active": 0b0100, "present": 0b0101}[e["status"]]
        fh, lh = _enc(e["first_h"], 0.05, n=2), _enc(e["last_h"], 0.05, n=2)
        return ([n, code >> 16, code & 0xFFFF, (status << 8) | e["count"], *fh, *lh]
                + _timestamp(e["first_ts"]) + _timestamp(e["last_ts"]))

    @classmethod
    def decode(cls, role: str, regs: Dict[int, int]):
        def words(key: str) -> List[int]:
            a = next(o[1] for o in cls.OBJECTS if o[3] == key)
            n = REGS[a - PDU][1]
            return [regs[a + i] for i in range(n)]
        if role == "running":
            return bool(words("ag3_2")[0] & (1 << 14))
        if role == "at_rated":
            return words("start_stop_state")[0] == RUNNING
        if role == "kw":
            return round(_dec(words("watts"), *SCALE["watts"]) / 1000.0, 3)
        if role == "hz":
            return round(_dec(words("hz"), *SCALE["hz"]), 3)
        if role == "volts":
            return float(words("v_ll")[0])
        if role == "shutdown":
            return bool(words("lamp")[0] & 1)
        if role == "warning":
            return bool(words("lamp")[0] & 4)
        if role == "in_auto":
            return words("ecs")[0] == ECS_AUTO
        if role == "fault_code":                           # the newest Active / Present event's SPN / FMI
            for n in range(LOG_ENTRIES):
                e = decode_log_entry(words(f"log{n + 1}"))
                if e.get("status") in ("active", "present"):
                    return e["code"]
            return 0
        if role in ("remote_start", "fault_reset"):
            return regs.get(cls.role_register(role), 0)
        raise KeyError(role)

    # ------------------------------------------------------------ writes
    def modbus_write(self, reg: int, value: int) -> bool:
        """One holding register write (PDU address); Reset Event takes its 32-bit value."""
        a = reg - PDU
        if a == 302:
            self.set_ecs(value)
        elif a == 1055:
            self.remote_initiate = 1 if value else 0
        elif a == 1056:
            self.estop_cmd = 1 if value else 0
            if value:
                self._raise("estop")
        elif a == 300:
            if value and self.state == COOLDOWN:
                self.timer = self.cooldown_s
        elif a == 304:
            if value:
                for e in self.log:
                    e["acked"] = True
                self._ecs_acked = True
        elif a == 1130:
            if value and not self.load_shed_in:
                self.load_shed = False
        elif a == 1048:
            self.reset_event(int(value))
        elif a == 733:
            if self.security != NO_ACCESS and int(value) <= self.security:
                self.security = int(value)
        elif a == 310:
            pass
        else:
            return False
        return True

    def bas_write(self, key: str, value: Any, seen: bool = True) -> None:
        reg = next(o[1] for o in CAT_OBJECTS if o[3] == key and o[5] == "cmd")
        self.modbus_write(reg, int(value))

    def _password(self, regs: List[int]) -> bool:
        """Write Access Password (700): 16 ASCII bytes, digits, padded with spaces (section 4.4)."""
        raw = b"".join(struct.pack(">H", r) for r in regs)
        if any(c not in b"0123456789 " for c in raw):
            return False
        if not self.scada_password or raw.decode().strip() == self.scada_password:
            self.security = 2                    # no Level 1 / 2 passwords: the next levels are granted
        return True

    def modbus_pdu(self, pdu: bytes, regs: Dict[int, int]) -> Tuple[bytes, str]:
        """The EMCP 4's own handling of one request (function codes, limits, exception codes, security)."""
        fc = pdu[0] if pdu else 0
        now = self.now()
        if self.scada_password and self._last_request is not None and now - self._last_request > SCADA_TIMEOUT_S:
            self.security = NO_ACCESS            # SCADA access timeout: 30 s without a request
        self._last_request = now

        def exc(code: int, why: str) -> Tuple[bytes, str]:
            return bytes([fc | 0x80, code]), f"{why} - exception {code:02X}"
        locked = self.security == NO_ACCESS
        if fc == 3:
            if len(pdu) < 5:
                return exc(2, "short request")
            start, count = struct.unpack(">HH", pdu[1:5])
            if not 1 <= count <= MAX_READ:
                return exc(2, f"count {count} (1-{MAX_READ})")
            first, last = start + 1, start + count
            if first not in DEFINED or last not in DEFINED:
                return exc(1, f"{first}-{last}: start or end address invalid")
            if any(a not in READABLE for a in range(first, last + 1)):
                return exc(3, f"{first}-{last}: not all Read registers")
            if locked and not all(a == 732 for a in range(first, last + 1)):
                return exc(3, "no SCADA access (Write Access Password)")
            vals = [regs.get(PDU + a, 0xFFFF) for a in range(first, last + 1)]
            return bytes([fc, 2 * count]) + struct.pack(f">{count}H", *vals), "ok"
        if fc == 6:
            if len(pdu) < 5:
                return exc(3, "short request")
            start, value = struct.unpack(">HH", pdu[1:5])
            return self._write_span(fc, start + 1, [value], locked, pdu[:5])
        if fc == 16:
            if len(pdu) < 6:
                return exc(3, "short request")
            start, count, nbytes = struct.unpack(">HHB", pdu[1:6])
            if not 1 <= count <= MAX_WRITE or nbytes != 2 * count or len(pdu) < 6 + nbytes:
                return exc(3, f"count {count} (1-{MAX_WRITE}) / byte count")
            values = list(struct.unpack(f">{count}H", pdu[6:6 + nbytes]))
            return self._write_span(fc, start + 1, values, locked, pdu[:5])
        return exc(1, f"function {fc} not supported")

    def _write_span(self, fc: int, first: int, values: List[int], locked: bool, echo: bytes) -> Tuple[bytes, str]:
        def exc(code: int, why: str) -> Tuple[bytes, str]:
            return bytes([fc | 0x80, code]), f"{why} - exception {code:02X}"
        last = first + len(values) - 1
        if first not in DEFINED or last not in DEFINED:
            return exc(2, f"{first}-{last}: register address invalid")
        if any(a not in WRITABLE for a in range(first, last + 1)):
            return exc(4, f"{first}-{last}: not a Write register")
        # whole registers only
        a = first
        writes: List[Tuple[int, List[int]]] = []
        while a <= last:
            reg = WRITABLE[a]
            n = REGS[reg][1]
            if reg != a or a + n - 1 > last:
                return exc(3, f"{reg} is {n} registers long")
            writes.append((reg, values[a - first:a - first + n]))
            a += n
        for reg, words in writes:
            if locked and reg != 700:
                return exc(4, "no SCADA access (Write Access Password)")
            if self.security != NO_ACCESS and WRITE_LEVEL.get(reg, 0) > self.security:
                return exc(4, f"{reg} needs security level {WRITE_LEVEL[reg]}")
            if reg in WRITE_VALUES and not WRITE_VALUES[reg][0] <= words[0] <= WRITE_VALUES[reg][1]:
                return exc(3, f"{reg} value {words[0]} out of range")
            if reg == 700:
                if not self._password(words):
                    return exc(3, "password: digits and spaces only")
                continue
            value = (words[0] << 16) | words[1] if len(words) == 2 else words[0]
            self.modbus_write(PDU + reg, value)
        return (echo if fc in (6, 16) else b""), "ok"

    # ------------------------------------------------------------ page
    def panel(self, key: str) -> None:
        if key in ("stop", "off"):
            self.set_ecs(ECS_STOP)
        elif key == "auto":
            self.set_ecs(ECS_AUTO)
        elif key in ("run", "manual"):
            self.set_ecs(ECS_RUN)
        elif key == "reset":
            if not self.fault_reset():
                raise ValueError(f"{self.tag}: reset needs the Engine Control Switch in STOP")
        elif key == "ack":
            self.modbus_write(PDU + 304, 1)
        else:
            raise KeyError(key)

    def points(self) -> Dict[str, Any]:
        r = self.modbus_registers(1.0)
        out = {}
        for o in CAT_OBJECTS:
            a, key = o[1], o[3]
            n = REGS[a - PDU][1]
            out[key] = r[a] if n == 1 else ((r[a] << 16) | r[a + 1] if n == 2 else r[a])
        return out

    def display_code(self) -> int:
        """The latched shutdown's SPN / FMI, else the newest active warning's."""
        for want in (SD, WN):
            for e in self.log:
                if e["status"] in ("active", "present") and EVENTS[e["key"]][2] == want:
                    return spn_fmi(*EVENTS[e["key"]][:2])
        return 0

    def switch_text(self) -> str:
        return ECS_TEXT[self.ecs]

    def view(self) -> Dict[str, Any]:
        v = super().view()
        code = self.display_code()
        v["fault_label"] = "{}-{}".format(*split_spn_fmi(code)) if code else ""   # SPN-FMI, not the packed word
        return v

    def status_text(self) -> str:
        sd = next((e for e in self.log if e["status"] in ("active", "present") and EVENTS[e["key"]][2] == SD), None)
        if sd is not None:
            spn, fmi, _s, text, _l = EVENTS[sd["key"]]
            return f"SHUTDOWN {spn}-{fmi} {text}" + (" (Present: reset in STOP)" if sd["status"] == "present" else "")
        st = self.state
        if st == STARTING:
            txt = ("Accelerating" if self.fired else
                   f"Cranking (cycle {self.attempt})" if self.attempt > 0 else f"Crank rest (cycle {-self.attempt})")
        elif st == COOLDOWN:
            txt = f"Cooldown {max(0.0, self.cooldown_s - self.timer):.0f} s"
        else:
            txt = STATE_TEXT[st].replace("_", " ").title()
        if st == RUNNING:
            txt += " · on bus" if self.cb_closed else " · breaker open"
        if self.load_demand_stopped and st == STOPPED:
            txt = "Stopped by load demand"
        return txt

    def generic_state(self) -> str:
        if self.shutdown:
            return "lockout"
        return {INIT: "off", PRE_CRANK: "starting", STARTING: "starting", RUNNING: "running",
                PRE_COOLDOWN: "stopping", COOLDOWN: "stopping", STOPPING: "stopping", STOPPED: "off",
                IDLING: "running"}[self.state]

    def codes(self) -> List[str]:
        out = []
        for e in self.log:
            if e["status"] in ("active", "present"):
                spn, fmi, sd, text, _l = EVENTS[e["key"]]
                out.append(f"{'SHUTDOWN' if sd else 'WARNING'} {spn}-{fmi} {text} ({e['status'].title()})")
        return out

    def view_fields(self) -> List[Tuple[str, str]]:
        lamp = {0: "off", 1: "RED", 4: "AMBER", 5: "RED + AMBER"}[self._lamp()]
        active = ", ".join(f"{EVENTS[e['key']][0]}-{EVENTS[e['key']][1]}" for e in self.log
                           if e["status"] in ("active", "present")) or "none"
        sec = "no access" if self.security == NO_ACCESS else f"level {self.security}"
        return [("ECS", ECS_TEXT[self.ecs]), ("State (206)", STATE_TEXT[self.state]), ("Lamp", lamp),
                ("Events", active), ("rpm", f"{self.rpm:.0f}"), ("Coolant", f"{self.coolant_c * 9 / 5 + 32:.0f} °F"),
                ("Oil", f"{self.oil_kpa * 0.145038:.0f} psi"), ("Battery", f"{self.batt_v:.1f} V"),
                ("SCADA", sec + (" · load shed" if self.load_shed else ""))]
