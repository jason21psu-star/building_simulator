"""
End-to-end BACnet tests of a simulator host: router + virtual network +
several equipment instances, talking to mock BAS controllers.

The "LAN" side is an in-process virtual network (the same path --demo uses),
so broadcasts (Who-Is, Who-Has, I-Am-Router-To-Network) work without real
network interfaces.  The only difference from the lab is the router's
upstream port type (virtual instead of BACnet/IP).
"""

import asyncio
import copy

import pytest
from bacpypes3.basetypes import BinaryPV
from bacpypes3.primitivedata import Null

from hvacsim import bacnet_io
from hvacsim.config import ConfigError, load_host_config, resolve_instance, validate
from hvacsim.mockbas import MockController
from hvacsim.runner import DEMO_LAN, Host

LAN = DEMO_LAN


def host_config(**over):
    tmpl = {
        "equipment": {"type": "hw_unit_heater", "params": {}},
        "commands": [{"object": "binary-output,1", "name": "HWV_CMD", "input": "valve_cmd"}],
        "controller": {
            "min_interval": 0.2,
            "writes": [
                {"signal": "fan_amps", "object_name": "uh{n}_fan_amps", "deadband": 0.05, "heartbeat": 5},
                {"signal": "space_temp", "object_name": "uh{n}_zone_temp", "deadband": 0.1, "heartbeat": 5},
            ],
        },
        "monitor": [{"object": "binary-value,101", "name": "AQUASTAT", "signal": "aquastat_closed"}],
    }
    insts = []
    for n, ctl in ((1, 240110), (2, 240110), (3, 240120)):
        inst = copy.deepcopy(tmpl)
        inst.update({"name": f"UH-{n}", "device_instance": 4010000 + n, "mac": n,
                     "vars": {"n": n}})
        inst["controller"]["device_instance"] = ctl
        insts.append(resolve_instance(inst, None, n - 1))
    cfg = {
        "host": {"name": "SIM-HOST-T", "device_instance": 4010000, "address": "unused",
                 "ip_network": 1, "virtual_network": 5001, "speed": 50.0, "step": 0.05},
        "instances": insts,
    }
    cfg.update(over)
    validate(cfg)
    return cfg


def make_controller(dev, mac, points):
    mock = MockController(dev, bacnet_io.virtual_port(1, LAN, 1, mac), name=f"BAS-{dev}")
    for name, obj in points:
        mock.add_point(name, obj, "noUnits")
    return mock


async def wait_for(predicate, timeout=10.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if predicate():
            return True
        await asyncio.sleep(0.1)
    return predicate()


def test_host_with_router_and_object_names():
    asyncio.run(_host_test())


async def _host_test():
    # demo=True -> router upstream on the in-process LAN; our own controllers instead of the demo ones
    host = Host(host_config(), demo=True, demo_controllers=False)
    # two units share controller 240110 (names at non-obvious object ids); no BAS points
    # file, so the simulator looks up the template names as they are
    bas_a = make_controller(240110, 0x20, [("uh1_fan_amps", "analog-input,7"), ("uh1_zone_temp", "analog-value,12"),
                                           ("uh2_fan_amps", "analog-input,8"), ("uh2_zone_temp", "analog-value,13")])
    # UH-3's controller is missing uh3_zone_temp_1 (trainee hasn't created it yet)
    bas_b = make_controller(240120, 0x21, [("uh3_fan_amps", "analog-input,1")])
    run = asyncio.create_task(host.run())
    try:
        await asyncio.sleep(0.3)
        # the BAS controller discovers the router and every instance behind it
        i_ams = await bas_a.app.who_is(4010000, 4010099, timeout=1)
        found = {i.iAmDeviceIdentifier[1]: str(i.pduSource) for i in i_ams}
        assert found.get(4010001) == "5001:1"
        assert found.get(4010002) == "5001:2"
        assert found.get(4010003) == "5001:3"
        assert 4010000 in found  # the router itself

        # network output: controller commands only UH-2's valve
        await bas_a.app.write_property(found[4010002], "binary-output,1", "present-value",
                                       BinaryPV.active, priority=10)
        uh1, uh2, uh3 = host.units
        assert await wait_for(lambda: uh2.model.inputs["valve_cmd"] is True, 3)
        assert uh1.model.inputs["valve_cmd"] is False

        # values arrive at the objects found by NAME
        assert await wait_for(lambda: bas_a.value("uh2_fan_amps") > 1.5, 15), "uh2_fan_amps never written"
        assert bas_a.value("uh1_fan_amps") < 0.2           # UH-1 fan is off
        assert 55 < bas_a.value("uh1_zone_temp") < 80
        assert 55 < bas_a.value("uh2_zone_temp") < 80
        p = uh2.link.points[0]
        assert p.objid[1] == 8 and str(p.objid[0]) == "analog-input" and p.found_by == "object-list"

        # missing object name is reported, the present one still works
        assert await wait_for(lambda: uh3.link.points[1].last_error != "", 5)
        assert "uh3_zone_temp" in uh3.link.points[1].last_error
        assert await wait_for(lambda: uh3.link.points[0].ok is True, 5)

        # input taken back in service -> write-access-denied reported
        bas_a.app.objectName["uh2_fan_amps"].outOfService = False
        uh2.link.points[0].last_value = None
        assert await wait_for(lambda: uh2.link.points[0].ok is False, 5)
        assert "Out_Of_Service" in uh2.link.points[0].last_error

        # retarget UH-1 to the other controller: name lookup starts over there
        uh1.link.retarget(240120)
        assert await wait_for(lambda: uh1.link.points[0].last_error != "", 5)
        assert "uh1_fan_amps" in uh1.link.points[0].last_error and "240120" in uh1.link.points[0].last_error

        # relinquish: back to relinquish default (closed)
        await bas_a.app.write_property(found[4010002], "binary-output,1", "present-value", Null(()), priority=10)
        assert await wait_for(lambda: uh2.model.inputs["valve_cmd"] is False, 3)
    finally:
        run.cancel()
        for m in (bas_a, bas_b):
            m.app.close()
        host.close()


def test_who_has_fallback(monkeypatch):
    """If the object-list cannot be read, names are found with Who-Has."""
    async def broken_scan(self, app, address, device):
        raise RuntimeError("no object list")
    monkeypatch.setattr(bacnet_io.NameDirectory, "_scan", broken_scan)
    asyncio.run(_who_has())


async def _who_has():
    cfg = host_config()
    cfg["instances"] = cfg["instances"][:1]
    host = Host(cfg, demo=True, demo_controllers=False)
    bas = make_controller(240110, 0x20, [("uh1_fan_amps", "analog-input,3"), ("uh1_zone_temp", "analog-value,4")])
    run = asyncio.create_task(host.run())
    try:
        assert await wait_for(lambda: all(p.ok for p in host.units[0].link.points), 15)
        assert host.units[0].link.points[0].found_by == "who-has"
        assert host.units[0].link.points[0].objid[1] == 3
    finally:
        run.cancel()
        bas.app.close()
        host.close()


def test_demo_mode_runs_whole_loop():
    asyncio.run(_demo())


async def _demo():
    host = Host(load_host_config("configs/station-1.yaml"), demo=True)
    host.speed = 50
    run = asyncio.create_task(host.run())
    try:
        # one demo controller per configured controller device (UH-1 -> 240104, UH-2 -> 240105)
        by_dev = {m.device_instance: m for m in host.mocks}
        uh1, uh2 = by_dev[240104], by_dev[240105]
        assert await wait_for(lambda: (uh1.value("fan_amps_1") or 0) > 1.5 and (uh2.value("fan_amps_1") or 0) > 1.5, 20)
        assert all(t.call for m in (uh1, uh2) for t in m.thermostats)
    finally:
        run.cancel()
        host.close()


def test_config_validation():
    cfg = host_config()
    bad = copy.deepcopy(cfg)
    bad["instances"][1]["mac"] = 1
    with pytest.raises(ConfigError):
        validate(bad)
    bad = copy.deepcopy(cfg)
    bad["host"]["virtual_network"] = 1
    with pytest.raises(ConfigError):
        validate(bad)
    with pytest.raises(ConfigError):
        resolve_instance({"name": "X", "device_instance": 5, "controller": {"writes": [{"object_name": "a_{zz}"}]}},
                         None, 0)


def test_station_config_template_vars():
    cfg = load_host_config("configs/station-1.yaml")
    uh = [i for i in cfg["instances"] if i["equipment"]["type"] == "hw_unit_heater"]
    names = [[w["object_name"] for w in i["controller"]["writes"]] for i in uh]
    assert names == [["fan_amps", "zone_temp"], ["fan_amps", "zone_temp"]]   # base names; the BAS names are in bas_points.csv
    assert uh[1]["equipment"]["params"]["hw_supply_temp"] == 140.0   # instance override
    assert uh[0]["equipment"]["params"]["hw_supply_temp"] == 180.0   # template value


def test_controller_address_qualification():
    assert bacnet_io.controller_address("192.168.1.20", 1) == "1:192.168.1.20"
    assert bacnet_io.controller_address("192.168.1.20:47808", 7) == "7:192.168.1.20:47808"
    assert bacnet_io.controller_address("1:192.168.1.20", 7) == "1:192.168.1.20"
    assert bacnet_io.controller_address(None, 1) is None


def test_station_names_come_from_the_bas_points_file():
    """Station 1's BAS uses _1 names; they come from configs/bas_points.csv, not from the code."""
    asyncio.run(_station_names())


async def _station_names():
    host = Host(load_host_config("configs/station-1.yaml"), demo=True, demo_controllers=False)
    try:
        pts = [(u.name, p) for u in host.units for link in u.all_links() for p in link.points]
        assert len(pts) == 298
        assert all(p.in_points_file is True for _u, p in pts)
        names = {(u, p.signal): p.object_name for u, p in pts}
        assert names[("AHU-1", "ma_temp")] == "ma_temp_1"
        assert names[("UH-2", "fan_amps")] == "fan_amps_1"
        assert names[("HWP-1", "b1_alarm")] == "b1_alarm_1"
        assert names[("VAV-3", "zone_temp_1")] == "zone_temp_1"
        assert all(n.endswith("_1") for n in names.values())
        assert {p.base_name for _u, p in pts} >= {"ma_temp", "fan_amps", "b1_alarm", "zone_temp"}
    finally:
        host.close()
