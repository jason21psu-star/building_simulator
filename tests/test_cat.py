"""Caterpillar G3512 with the EMCP 4.4, from the EMCP 4 SCADA Data Links guide (docs/CAT_EMCP4_DESIGN.md)."""

import csv
import struct

import pytest

from hvacsim.modbus_tcp import ModbusTcpServer
from hvacsim.models.components.gensets import genset_class
from hvacsim.models.components.gensets.cat_emcp44 import (ECS_AUTO, ECS_RUN, ECS_STOP, EVENTS, NO_ACCESS, PDU,
                                                          RUNNING, STOPPED, CatEmcp44, decode_log_entry, spn_fmi)
from hvacsim.models.gen_plant import GenPlant

CFG = {"tag": "GEN-1", "pre": "gen1", "kw_rating": 1000.0, "volts": 480.0}


def cat(faults=None, **settings):
    cfg = {**CFG, **settings}
    return CatEmcp44("GEN-1", {**cfg, **CatEmcp44.settings_for(cfg)}, faults if faults is not None else set(), None)


def run(u, seconds, h=0.5, close=False, kw=0.0):
    for _ in range(int(seconds / h)):
        u.step(h, 15.0, 60.0 if u.cb_closed else None)
        if close and u.at_rated and u.start_request:
            u.cb_closed = True
        if u.cb_closed:
            u.kw, u.kvar = kw, 0.5 * kw


def reg(u, address, n=1):
    r = u.modbus_registers(0.85)
    words = [r[PDU + address + i] for i in range(n)]
    return words[0] if n == 1 else (words[0] << 16) | words[1]


class Link:
    """The EMCP's own Modbus handling, as a client sees it (guide addresses; on the wire address - 1)."""

    def __init__(self, u):
        self.u = u
        self.t = 0.0
        u.now = lambda: self.t

    def pdu(self, *a):
        return self.u.modbus_pdu(struct.pack(*a), self.u.modbus_registers(0.85))[0]

    def read(self, address, n=1):
        return self.pdu(">BHH", 3, address - 1, n)

    def write(self, address, value):
        return self.pdu(">BHH", 6, address - 1, value)

    def write_many(self, address, values):
        return self.pdu(f">BHHB{len(values)}H", 16, address - 1, len(values), 2 * len(values), *values)


def ok(resp):
    assert not resp[0] & 0x80, resp
    return resp


def words(resp):
    return list(struct.unpack(f">{resp[1] // 2}H", resp[2:]))


# ----- scaling (Appendix A) -------------------------------------------------------------

def test_scaling_and_offsets():
    u = cat()
    u.remote_initiate = 1
    run(u, 60, close=True, kw=700.0)
    assert u.at_rated and u.cb_closed
    assert reg(u, 203) == round(u.rpm / 0.125)                         # 0.125 rpm/bit
    assert reg(u, 201) == round((u.coolant_c + 273.0) / 0.03125)       # 0.03125 °C/bit, -273 °C
    assert reg(u, 200) == round(u.oil_kpa / 0.125)
    assert reg(u, 202) == round(u.batt_v / 0.05)
    assert reg(u, 102) == round(60.0 * 128)                            # 1/128 Hz/bit
    assert reg(u, 106, 2) == 2_000_000_000 + 700_000                   # 1 W/bit, offset -2,000,000,000 W
    assert reg(u, 105) == round((70.0 + 251.0) / 0.0078125)            # % kW, offset -251 %
    assert reg(u, 103) == round((0.85 + 1.0) * 16384)                  # PF 1/16384, offset -1.0
    assert reg(u, 100) == 480 and reg(u, 148) == round(480 / 3 ** 0.5)
    assert u.role("kw") == pytest.approx(700.0) and u.role("hz") == pytest.approx(60.0)
    assert reg(u, 204, 2) == round(u.run_s / 3600.0 / 0.05)            # 0.05 h/bit
    assert reg(u, 213, 2) == 1 and reg(u, 215, 2) == 1


# ----- start / stop control (section 5.5) ---------------------------------------------

def test_ecs_and_remote_initiate():
    u = cat()
    run(u, 5)
    assert reg(u, 206) == STOPPED and reg(u, 301) == ECS_AUTO
    u.modbus_write(PDU + 1055, 1)                                      # Remote Initiate in AUTO
    run(u, 30)
    assert reg(u, 206) == RUNNING and u.role("running")
    u.modbus_write(PDU + 1055, 0)
    run(u, 5)
    assert reg(u, 206) == 5 and 290 <= reg(u, 1054) <= 300            # COOLDOWN, time remaining
    u.modbus_write(PDU + 300, 1)                                       # Bypass Cooldown
    run(u, 20)
    assert reg(u, 206) == STOPPED and not u.running
    u.modbus_write(PDU + 302, ECS_RUN)                                 # ECS RUN: starts without an initiate
    run(u, 30)
    assert u.at_rated and not u.in_auto
    assert reg(u, 351) & (1 << 8)                                      # ECS not in Auto (Alarm Group 3)
    u.modbus_write(PDU + 302, ECS_STOP)                                # ECS STOP: cooldown, then stop
    run(u, 30)
    assert reg(u, 206) == 5
    u.modbus_write(PDU + 1055, 1)                                      # initiate ignored outside AUTO
    run(u, 300)
    assert reg(u, 206) == STOPPED


def test_emergency_stop_command():
    u = cat()
    u.remote_initiate = 1
    run(u, 30)
    u.modbus_write(PDU + 1056, 1)
    run(u, 1)
    assert reg(u, 206) == 6 and not u.cb_closed                        # STOPPING at once, no cooldown
    run(u, 10)
    assert not u.running and u.shutdown and u.generic_state() == "lockout"
    assert reg(u, 350) & 1 and reg(u, 335) & 1                         # E-stop shutdown bit, red lamp
    code = spn_fmi(970, 31)
    assert u.display_code() == code and u.role("fault_code") == code
    assert u.view()["fault_label"] == "970-31"
    u.set_ecs(ECS_STOP)
    assert not u.reset_event(code)                                     # command still True: condition present
    u.modbus_write(PDU + 1056, 0)
    run(u, 1)
    assert decode_log_entry([reg(u, 1500 + i) for i in range(14)])["status"] == "present"
    assert u.reset_event(code) and not u.shutdown


def test_crank_cycles_and_overcrank():
    u = cat(faults={"fail_to_start"})
    u.remote_initiate = 1
    seen = []
    for _ in range(140):
        run(u, 0.5)
        seen.append(u.status_text())
    assert "Cranking (cycle 1)" in seen and "Crank rest (cycle 1)" in seen and "Cranking (cycle 3)" in seen
    assert u.shutdown and u.display_code() == spn_fmi(1664, 31)
    assert reg(u, 213, 2) == 3 and reg(u, 215, 2) == 0
    assert reg(u, 350) & (1 << 1)                                      # overcrank shutdown bit
    # 10 s crank, 10 s rest, 3 cycles: overcrank about 50 s after the start
    v = cat(faults={"fail_to_start"})
    run(v, 5)                                                          # control powered up (INIT)
    v.remote_initiate = 1
    t = 0.0
    while not v.shutdown:
        run(v, 0.5)
        t += 0.5
    assert 50.0 <= t <= 53.0                                          # + one step each for pre-crank and the trip


# ----- events (section 5.7) ---------------------------------------------------------------

def test_event_log_format_and_reset_rules():
    f = {"low_battery"}
    u = cat(faults=f)
    u.remote_initiate = 1
    run(u, 30)
    u.modbus_write(PDU + 1056, 1)                                      # an E-stop shutdown on top
    run(u, 5)
    u.modbus_write(PDU + 1056, 0)
    run(u, 1)
    link = Link(u)
    log = [decode_log_entry(words(ok(link.read(1500 + 14 * n, 14)))) for n in range(3)]
    assert (log[0]["spn"], log[0]["fmi"], log[0]["status"]) == (970, 31, "present")   # newest first
    assert (log[1]["spn"], log[1]["fmi"], log[1]["status"]) == (168, 18, "active")
    assert log[0]["count"] == 1 and log[0]["index"] == 0 and log[0]["last_hours"] >= 0.0
    assert log[2] == {"status": "unavailable"}
    assert words(ok(link.read(334)))[0] == 2 and words(ok(link.read(335)))[0] == 5      # red + amber
    # Reset Event: SPN / FMI as one 32-bit value, only in STOP, only once the condition has gone
    code = spn_fmi(970, 31)
    ok(link.write_many(1048, [code >> 16, code & 0xFFFF]))
    assert u.shutdown                                                  # ECS in AUTO: not reset (A)
    ok(link.write(302, ECS_STOP))
    ok(link.write_many(1048, [code >> 16, code & 0xFFFF]))
    assert not u.shutdown
    low = spn_fmi(168, 18)
    ok(link.write_many(1048, [low >> 16, low & 0xFFFF]))               # warning still present: stays
    assert u.role("warning")
    f.clear()
    run(u, 1)
    assert not u.role("warning")                                       # warnings clear with their condition
    assert words(ok(link.read(334)))[0] == 0
    # a second occurrence counts up in the same entry
    u.set_ecs(ECS_AUTO)
    u.modbus_write(PDU + 1056, 1)
    run(u, 1)
    e = decode_log_entry(words(ok(link.read(1500, 14))))
    assert e["spn"] == 970 and e["count"] == 2 and e["status"] == "active"


def test_alarm_group_3_and_acknowledge():
    u = cat(faults={"low_battery", "charger_fail"})
    u.remote_initiate = 1
    run(u, 30)
    c2 = reg(u, 351)
    assert c2 & (1 << 14) and c2 & (1 << 10) and c2 & (1 << 12)       # running, low battery, charger AC
    assert reg(u, 352) & (1 << 10)                                     # horn
    u.modbus_write(PDU + 304, 1)                                       # Acknowledge All Events
    assert not reg(u, 352) & (1 << 10) and reg(u, 351) & (1 << 10)    # horn silenced, event still active
    assert reg(u, 342) == reg(u, 343) == reg(u, 346) == 0              # groups 1 / 2: not configured (A)
    for key, (spn, fmi, sd, _t, loc) in EVENTS.items():
        if loc:
            assert loc[0] == (1 if sd else 2), key


def test_load_shed_1129_1130():
    u = cat()
    u.load_shed_in = True
    run(u, 1)
    assert reg(u, 1129) == 1
    u.modbus_write(PDU + 1130, 1)                                      # master still shedding: stays
    assert reg(u, 1129) == 1
    u.load_shed_in = False
    run(u, 1)
    assert reg(u, 1129) == 1                                           # latched until reset
    u.modbus_write(PDU + 1130, 1)
    assert reg(u, 1129) == 0


# ----- Modbus behaviour (sections 4.2, 6.2) ------------------------------------------------

def test_emcp_limits_and_exception_codes():
    u = cat()
    link = Link(u)
    assert len(words(ok(link.read(100, 49)))) == 49                    # 100-148 in one read
    assert len(words(ok(link.read(1500, 125)))) == 125                 # up to 125 registers
    assert link.read(1500, 126) == bytes([0x83, 0x02])                 # count > 125
    assert link.read(150, 1) == bytes([0x83, 0x01])                    # address invalid
    assert link.read(300, 2) == bytes([0x83, 0x03])                    # span holds a Write register
    assert link.write(206, 1) == bytes([0x86, 0x04])                   # not a Write register
    assert link.write(999, 1) == bytes([0x86, 0x02])                   # address invalid
    assert link.write(302, 7) == bytes([0x86, 0x03])                   # value out of range
    assert link.write(1048, 1) == bytes([0x86, 0x03])                  # Reset Event is two registers
    assert link.pdu(">BHH", 4, 99, 1) == bytes([0x84, 0x01])           # function 4 not supported
    assert link.pdu(">BHH", 1, 0, 1) == bytes([0x81, 0x01])
    assert link.write_many(1055, [1] * 124)[0] == 0x90                 # write count > 123
    ok(link.write(1055, 1))
    assert u.remote_initiate == 1
    assert words(ok(link.read(203)))[0] == 0
    assert words(ok(link.read(117)))[0] == 0xFFFF                      # in the guide, not modelled: n/a


def test_security_levels_and_scada_timeout():
    u = cat()
    link = Link(u)
    assert words(ok(link.read(732)))[0] == 2                           # no passwords: level 2 granted
    s = cat(scada_password="1234")
    link = Link(s)
    assert words(ok(link.read(732)))[0] == NO_ACCESS
    assert link.read(203)[0] == 0x83 and link.write(1055, 1)[0] == 0x86
    pw = lambda txt: list(struct.unpack(">8H", txt.ljust(16).encode()))
    ok(link.write_many(700, pw("9999")))                               # wrong password: no change
    assert words(ok(link.read(732)))[0] == NO_ACCESS
    assert link.write_many(700, pw("12a4")) == bytes([0x90, 0x03])     # digits and spaces only
    ok(link.write_many(700, pw("1234")))
    assert words(ok(link.read(732)))[0] == 2
    ok(link.write(1055, 1))
    link.t += 29.0
    ok(link.read(203))                                                 # a request inside 30 s keeps access
    link.t += 31.0
    assert link.read(203)[0] == 0x83                                   # 30 s without a request: access dropped
    assert words(ok(link.read(732)))[0] == NO_ACCESS
    ok(link.write_many(700, pw("1234")))
    ok(link.write(733, 0))                                             # drop to level 0
    code = spn_fmi(970, 31)
    assert link.write_many(1048, [code >> 16, code & 0xFFFF]) == bytes([0x90, 0x04])   # needs level 1
    with pytest.raises(ValueError, match="8 digits"):
        cat(scada_password="12ab")


# ----- the plant ----------------------------------------------------------------------------

def cat_plant():
    rows = list(csv.DictReader(open("configs/gen_plant/generators_cat.csv")))
    return GenPlant({"clock_start": "2026-01-14 10:00", "building_kw_occ": 1800.0}, layout={"generators": rows}, seed=1)


def test_all_cat_plant_through_an_outage():
    m = cat_plant()
    assert [type(g["unit"]).MODEL for g in m.gens] == ["cat_emcp44"] * 4
    srv = ModbusTcpServer(m.modbus_units())
    m.step(1.0)
    m.set_utility(False)
    for _ in range(60):
        m.step(1.0)
    assert sum(1 for g in m.gens if g["unit"].cb_closed) >= 2
    assert all(a["pos"] == "E" for a in m.ats)
    # what the demo logic reads: at_rated by the vendor's register (206 at 40206)
    cls = genset_class("cat_emcp44")
    r = cls.role_register("at_rated")
    assert r == 40206
    resp = ok(srv.handle(1, struct.pack(">BHH", 3, r - 40001, 1)))
    assert cls.decode("at_rated", {r: struct.unpack(">H", resp[2:])[0]})
    # breaker, bus and paralleling state in the EMCP's own registers
    u = m.gens[0]["unit"]
    assert reg(u, 1065) == 1 and reg(u, 1070) == 1 and reg(u, 1111) == 13 and reg(u, 1120) == 2
    # no gateway: an offline EMCP does not answer
    m.set_fault("gen1_comm_loss", True)
    assert srv.handle(1, struct.pack(">BHH", 3, 205, 1)) == b""
    # utility back: 30 min retransfer delay, then the sets cool down (5 min) and stop
    m.set_fault("gen1_comm_loss", False)
    m.set_utility(True)
    for _ in range(1800 + 400):
        m.step(2.0)
    assert not any(g["unit"].running for g in m.gens)
