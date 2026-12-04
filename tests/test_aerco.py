"""AERCO Benchmark 4000 with the Edge [i] controller, from its manuals (docs/AERCO_BMK_DESIGN.md)."""

import asyncio
import random
import struct

import pytest

from hvacsim.models.components.boilers import boiler_class
from hvacsim.models.components.boilers.aerco_bmk import (AercoBenchmark, input_to_valve, valve_to_input)
from hvacsim.models.components.vendor import bacnet_device, objects_table

CFG = {"tag": "B-3", "pre": "b3", "sim_device": 4010053, "mac": 53, "input_mbh": 4000.0, "design_gpm": 400.0,
       "min_flow_gpm": 120.0, "turndown": 15.0}


def bmk(model="aerco_bmk", faults=None, **settings):
    cls = boiler_class(model)
    cfg = {**CFG, **settings}
    return cls("B-3", {**cfg, **cls.settings_for(cfg)}, faults if faults is not None else set(), random.Random(1),
               t_init=120.0)


def go(u, seconds, gpm=400.0, ewt=130.0, h=1.0):
    seen = []
    for _ in range(int(seconds / h)):
        u.step(h, gpm, ewt, 70.0)
        if not seen or seen[-1] != u.message_code:
            seen.append(u.message_code)
    return seen


def fire(u, valve=70.0, seconds=300):
    u.bas_write("direct_drive", valve)
    return go(u, seconds)


# ----- valve table, start / stop levels -------------------------------------------------

def test_valve_to_input_table_3_7a():
    for v, pct in ((23, 5.7), (30, 11.4), (50, 30.1), (70, 59.7), (90, 89.6), (100, 100.0)):
        assert valve_to_input(v) == pytest.approx(pct)
        assert input_to_valve(pct) == pytest.approx(v)
    assert valve_to_input(45) == pytest.approx(25.35, abs=0.01)
    # the demo's firing % -> valve, never below 30 % (above the 27 % start level)
    assert AercoBenchmark.encode_role("rate_cmd", 60.0) == pytest.approx(70.2, abs=0.1)
    assert AercoBenchmark.encode_role("rate_cmd", 5.0) == 30.0
    assert AercoBenchmark.encode_role("rate_cmd", 0.0) == 0.0
    assert AercoBenchmark.encode_role("enable", True) == 0.0 and AercoBenchmark.encode_role("enable", False) == 85.0


def test_message_codes_through_the_start_sequence():
    u = bmk()
    assert go(u, 60) == [2]                                    # Direct Drive at 0 %: Standby
    seen = fire(u, 70.0)
    # Wait (aux delay), Purging, Cleaning Igniter, Pre Ignition, Ignition Trial, Flame Proven, Warmup, Flame Proven
    assert seen == [38, 4, 70, 69, 5, 6, 7, 6]
    assert u.unit_status == 3 and u.generic_state() == "running"
    assert u.valve == pytest.approx(70.0) and u.role("firing") == pytest.approx(59.7, abs=0.1)
    assert u.q > 0.5 * 4000e3 and u.pump_request
    # the 2 minute warm-up is the first start only
    u.bas_write("direct_drive", 0.0)
    go(u, 60)
    assert fire(u, 70.0, 120)[-1] == 6 and 7 not in fire(u, 70.0, 1)


def test_start_and_stop_levels():
    u = bmk()
    fire(u, 25.0, 120)                                         # below the 27 % Start Level: stays off
    assert u.seq == "standby" and not u.flame
    fire(u, 27.0, 200)
    assert u.flame
    fire(u, 24.0, 60)                                          # between the levels: keeps firing
    assert u.flame and u.valve == pytest.approx(24.0)
    fire(u, 23.0, 2)                                           # at the 23 % Stop Level: off
    assert not u.flame and u.seq == "standby"
    fire(u, 30.0, 20)                                          # On Delay 30 s before it may restart
    assert u.seq == "standby"
    fire(u, 30.0, 20)
    assert u.seq != "standby"
    # BAS "idling" a boiler at 20 % turns it off
    fire(u, 60.0, 200)
    fire(u, 20.0, 2)
    assert not u.flame


def test_max_valve_and_out_of_range_direct_drive():
    u = bmk()
    u.bas_write("max_valve", 80.0)
    fire(u, 100.0, 300)
    assert u.valve == pytest.approx(80.0)
    u.bas_write("direct_drive", 150.0)                         # inside 0-9999 but no valve position
    go(u, 5)
    assert u.message_code == 39 and not u.flame and u.alarm
    u.bas_write("direct_drive", 60.0)
    go(u, 5)
    assert u.message_code != 39 and not u.alarm                # "Fault": clears by itself


# ----- Remote Setpoint ----------------------------------------------------------------

def test_remote_setpoint_pid():
    u = bmk(bms_type="setpoint")
    assert u.av["op_mode"] == 1.0
    u.bas_write("remote_sp", 160.0)
    go(u, 900, gpm=200.0, ewt=130.0)
    assert u.flame and u.unit_status == 3
    assert u.role("supply_t") == pytest.approx(160.0, abs=3.0)
    assert u.points()["active_sp"] == 160.0
    # clamped to the Setpoint High Limit (AV19)
    u.bas_write("remote_sp", 215.0)
    go(u, 5, gpm=200.0)
    assert u.active_sp == 200.0
    # no load: the outlet rises to setpoint + Shutoff Delay Temp and the unit stops
    u.bas_write("remote_sp", 140.0)
    go(u, 600, gpm=200.0, ewt=150.0)
    assert not u.flame


# ----- enable, BAS comm loss ----------------------------------------------------------

def test_remote_disable_code():
    u = bmk()
    fire(u, 60.0)
    u.bas_write("remote_disable", 85.0)
    go(u, 5)
    assert not u.flame and u.unit_status == 0 and u.message_code == 98
    assert not u.bas_value_ok("remote_disable", 50.0)          # only 0 or 85
    u.bas_write("remote_disable", 50.0)
    assert u.av["remote_disable"] == 85.0
    u.bas_write("remote_disable", 0.0)
    go(u, 120)
    assert u.flame
    # Allow System Disable = No: the code is ignored
    v = bmk(allow_system_disable=False)
    v.bas_write("remote_disable", 85.0)
    fire(v, 60.0)
    assert v.flame


def test_bas_comm_timeout_to_shutdown():
    u = bmk()
    fire(u, 60.0)
    u.comm_ok = False
    go(u, 59)
    assert u.flame                                             # inside the 60 s BAS Comm Timeout
    go(u, 2)
    assert not u.flame and u.message_code == 39 and u.unit_status == 5 and u.alarm
    go(u, 300)
    assert "WARNING 105 No BAS Communication" in u.codes()
    u.comm_ok = True                                           # writes resume: the "Fault" clears itself
    go(u, 1)
    assert u.message_code != 39 and not u.alarm
    go(u, 120)
    assert u.flame


def test_bas_comm_timeout_to_constant_setpoint():
    u = bmk(failsafe_mode=1.0)
    fire(u, 60.0)
    u.bas_idle_s = 61.0                                        # the runner's stamp: no BAS writes for 61 s
    go(u, 900, gpm=200.0)
    assert u.flame and u.unit_status == 4 and u.generic_state() == "running"
    assert u.role("local") is True
    assert u.role("supply_t") == pytest.approx(140.0, abs=3.0)  # Unit Failsafe Setpoint
    u.bas_idle_s = 400.0
    go(u, 1, gpm=200.0)
    assert u.message_code == 105                               # warning; keeps running


# ----- interlocks, faults, CLEAR -------------------------------------------------------

def test_delayed_interlock_after_the_auxiliary_delay():
    u = bmk()
    u.louver_ok = False
    seen = fire(u, 60.0, 29)
    assert seen == [38] and not u.alarm
    go(u, 2)
    assert u.message_code == 13 and u.alarm and u.generic_state() == "lockout"
    u.louver_ok = True
    go(u, 60)
    assert u.message_code == 13                                # "Fault, Reset": waits for CLEAR
    u.panel("clear")
    go(u, 120)
    assert u.flame
    u.louver_ok = False                                        # lost while firing
    go(u, 1)
    assert u.message_code == 13 and not u.flame


def test_remote_interlock_restarts_by_itself():
    u = bmk()
    fire(u, 60.0)
    go(u, 5, gpm=0.0)
    assert u.message_code == 12 and not u.flame and u.unit_status == 5
    assert u.role("flow_switch") is False
    go(u, 1)                                                   # flow back: no CLEAR needed
    assert u.message_code != 12
    go(u, 120)
    assert u.flame


def test_clear_rules():
    f = {"high_limit_trip"}
    u = bmk(faults=f)
    go(u, 2)
    assert u.message_code == 8
    u.panel("clear")
    assert u.latched == 8                                      # cause still there
    f.clear()
    u.panel("clear")
    assert u.latched == 0
    # no flame at ignition: 22 straight away (OMM-0145 section 5), CLEAR restarts
    f.add("ignition_fail")
    fire(u, 60.0, 120)
    assert u.message_code == 22 and u.cycles == 0
    f.clear()
    u.panel("clear")
    fire(u, 60.0, 120)
    assert u.flame
    # a flame loss while running: fault purge, retry pause, ignition retry; a second one is 23
    u._dropout_in = 1.0
    f.add("flame_unstable")
    seen = go(u, 70)
    assert seen[:2] == [50, 51] and 49 in seen
    go(u, 30)
    assert u.flame
    u._dropout_in = 1.0
    go(u, 3)
    assert u.message_code == 23 and u.alarm


def test_warnings_keep_it_running():
    f = set()
    u = bmk(faults=f)
    fire(u, 60.0)
    f.add("return_sensor_short")
    go(u, 5)
    assert u.flame and u.message_code == 56 and not u.alarm
    f.clear()
    f.add("hx_scaled")
    fire(u, 100.0, 120)
    go(u, 120, ewt=150.0)
    assert u.message_code in (54, 55)


def test_power_loss_shows_25():
    u = bmk()
    fire(u, 60.0)
    u.powered = False
    go(u, 10)
    assert u.generic_state() == "no_power" and not u.flame
    u.powered = True
    go(u, 1)
    assert u.message_code == 25 and not u.alarm                # shown after power returns
    go(u, 100)
    assert u.flame and u.message_code == 7                     # warm-up again after a power loss


def test_too_many_cycles():
    u = bmk()
    u._starts.extend([u.clock] * 200)
    go(u, 2)
    assert u.message_code == 71


# ----- integration lists ---------------------------------------------------------------

def test_bacnet_objects_tables_4_1_and_4_2():
    rows = {(r["kind"], r["address"]): r for r in objects_table(AercoBenchmark)}
    for n in (0, 1, 4, 12, 13, 18, 19, 20, 21, 22, 23, 24, 25, 44, 45, 46, 47, 48, 49, 80):
        assert rows[("analog-value", n)]["role"] == "cmd", n
    for n in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 13, 15, 16, 17, 18, 19, 64, 147, 151, 152):
        assert rows[("analog-input", n)]["role"] == "read", n
    assert {k for k, _n in rows} == {"analog-value", "analog-input"}      # AI and AV only
    assert rows[("analog-input", 2)]["name"] == "Outlet:" and rows[("analog-value", 1)]["name"] == "Net Direct Drive"
    dev = bacnet_device(AercoBenchmark, CFG, "boiler")
    cmd = {c["object"]: c for c in dev["commands"]}
    assert cmd["analog-value,4"]["min"] == 20 and cmd["analog-value,4"]["max"] == 245
    assert cmd["analog-value,80"]["allowed"] == [0.0, 85.0]
    assert cmd["analog-value,12"]["relinquish_default"] == 2.0 and cmd["analog-value,13"]["relinquish_default"] == 3.0
    assert cmd["analog-value,47"]["relinquish_default"] == 23.0 and cmd["analog-value,48"]["relinquish_default"] == 27.0
    u = bmk()
    u.bas_write("sh_sp", 300.0)                                # out of range: refused
    assert u.av["sh_sp"] == 130.0


def test_bas_temp_format_celsius():
    u = bmk(bas_temp_format="C")
    units = {o[3]: o[4] for o in AercoBenchmark.objects_for({**CFG, "bas_temp_format": "C"})}
    assert units["outlet"] == units["sh_sp"] == "degreesCelsius"
    assert u.av["sh_sp"] == pytest.approx(54.4, abs=0.1)
    assert AercoBenchmark.cmd_range("temp_hi_limit", {"bas_temp_format": "C"}) == (4.4, 98.9)
    fire(u, 60.0)
    assert u.points()["outlet"] == pytest.approx((u.t_hx - 32) / 1.8, abs=0.1)
    assert u.role("supply_t") == pytest.approx(u.t_hx, abs=0.1)        # roles stay °F


def test_modbus_point_list_and_32_bit_counters():
    from hvacsim.modbus_tcp import ModbusTcpServer
    from hvacsim.models.hw_plant import HwPlant
    lay = {"boilers": [{"tag": "B-1", "controller_device": 242001, "model": "aerco_bmk_modbus", "unit_id": 3,
                        "input_mbh": 4000, "turndown": 15}],
           "primary_pumps": [{"tag": "PHWP-1", "boiler": "B-1", "controller_device": 242001}]}
    m = HwPlant({"sensor_noise": 0.0}, layout=lay, seed=1)
    assert m.bacnet_devices() == []
    srv = ModbusTcpServer(m.modbus_units())

    def ok(resp):
        assert not resp[0] & 0x80, resp
        return resp
    ok(srv.handle(3, struct.pack(">BHH", 6, 1, 70)))           # 40002 Net Direct Drive 70 %
    assert srv.handle(3, struct.pack(">BHH", 6, 4, 300)) == bytes([0x86, 0x03])   # 40005 SH Setpoint 300: 03
    assert srv.handle(3, struct.pack(">BHH", 6, 80, 50)) == bytes([0x86, 0x03])   # 40081 only 0 / 85
    assert srv.handle(3, struct.pack(">BHH", 6, 2, 1)) == bytes([0x86, 0x02])     # 40003 not in the list
    r = ok(srv.handle(3, struct.pack(">BHH", 3, 15, 1)))      # 40016 Remote Signal = 3 (BAS)
    assert struct.unpack(">H", r[2:])[0] == 3
    m.inputs["louver"] = True
    m.inputs["phwp1_ss"], m.inputs["phwp1_vfd_spd"] = True, 91.7
    m.inputs["shwp1_ss"], m.inputs["shwp1_vfd_spd"] = True, 80.0
    for _ in range(60):
        m.step(5.0)
    u = m.boilers[0]["unit"]
    assert u.flame and m.signals["b1.valve_pos"] == pytest.approx(70.0)
    u.run_hours, u.cycles = 70001.7, 123456
    r = ok(srv.handle(3, struct.pack(">BHH", 4, 0, 19)))      # 30001-30019
    regs = struct.unpack(">19H", r[2:])
    assert regs[0] == 6 and regs[1] == 3                       # Flame Proven, Remote
    assert regs[2] == round(u.t_hx) and regs[8] == 70
    assert (regs[11] << 16) | regs[12] == 123456               # 30012-30013 Run Cycles
    assert (regs[13] << 16) | regs[14] == 70001                # 30014-30015 Run Hours


# ----- station 1: B-3 is an AERCO -------------------------------------------------------

def test_station_1_mixed_plant_over_bacnet():
    asyncio.run(_station())


async def _station():
    from bacpypes3.apdu import ErrorRejectAbortNack
    from bacpypes3.pdu import Address
    from bacpypes3.primitivedata import ObjectIdentifier, Real

    from hvacsim.config import load_host_config
    from hvacsim.runner import Host
    cfg = load_host_config("configs/station-1.yaml")
    cfg["instances"] = [i for i in cfg["instances"] if i["name"] in ("WX-1", "HWP-1")]
    cfg["host"]["speed"] = 20.0
    host = Host(cfg, demo=True)
    pu = host.unit("HWP-1")
    assert [type(b["unit"]).MODEL for b in pu.model.boilers] == ["lochinvar_crest", "lochinvar_crest", "aerco_bmk"]
    b3 = pu.facets[2]
    names = {str(o.objectName): o for o in b3.app.objectIdentifier.values()}
    assert {"Net Direct Drive", "SH Operating Mode", "Remote Disable Code", "Message Code", "Outlet:"} <= set(names)
    assert str(names["Outlet:"].units) == "degrees-fahrenheit"
    task = asyncio.create_task(host.run())
    try:
        await asyncio.sleep(2.0)
        client = host.mocks[0].app
        addr = Address(b3.address)
        with pytest.raises(ErrorRejectAbortNack) as err:    # SH Setpoint 20-245 °F
            await client.write_property(addr, ObjectIdentifier("analog-value,4"), "present-value", Real(300.0),
                                        priority=16)
        assert str(err.value.errorCode) == "value-out-of-range"
        assert float(names["SH Setpoint:"].presentValue) == 130.0
        await client.write_property(addr, ObjectIdentifier("analog-value,4"), "present-value", Real(150.0),
                                    priority=16)
        await asyncio.sleep(1.0)
        assert pu.model.boilers[2]["unit"].av["sh_sp"] == 150.0
        # the demo logic writes the Edge's mode and Remote Signal
        loop = asyncio.get_running_loop()
        end = loop.time() + 20
        while loop.time() < end and pu.model.signals["b3.remote_signal"] != 3.0:
            await asyncio.sleep(0.5)
        assert pu.model.signals["b3.op_mode"] == 2.0 and pu.model.signals["b3.remote_signal"] == 3.0
        assert not task.done()
    finally:
        task.cancel()
        host.close()


def test_edge_field_says_what_the_boiler_is_using():
    u = bmk()
    use = lambda: dict(u.view_fields())["Edge"]
    assert dict(u.view_fields())["Mode"] == "Direct Drive / remote signal BAS"
    u.bas_write("direct_drive", 60.0)
    assert use() == "valve from the BAS: Net Direct Drive 60 %"
    u.bas_write("direct_drive", 150.0)
    assert use() == "BAS valve 150 % out of range (fault 39)"
    u.bas_write("remote_disable", 85.0)
    assert use() == "BAS disabled (Remote Disable Code 85)"
    u.bas_write("remote_disable", 0.0)
    u.bas_idle_s = 61.0
    assert use() == "BAS TIMEOUT → off (fault 39)"
    assert bmk(failsafe_mode=1.0, bms_type="setpoint").bms_in_use().startswith("setpoint from the BAS")
