"""
BACnet COV (SubscribeCOV) on the simulator's objects.

Regression: analog objects had no covIncrement, so the first value change after a
COV subscription raised inside the simulation step and stopped the host; multi-state
objects refused subscriptions (bacpypes3 0.1.0 gives them the analog criteria).
"""

import asyncio

import pytest
from bacpypes3.pdu import Address
from bacpypes3.primitivedata import ObjectIdentifier

from hvacsim import bacnet_io
from hvacsim.config import load_host_config
from hvacsim.models.base import EquipmentModel, SignalDef
from hvacsim.runner import Host


class _M(EquipmentModel):
    TYPE = "cov_test"
    INPUTS = [SignalDef("cmd_a", "analog", "percent", "", 0.0), SignalDef("cmd_b", "binary", default=False),
              SignalDef("cmd_m", "analog", "noUnits", "", 0.0)]
    SIGNALS = [SignalDef("a", "analog", "degreesFahrenheit", "", 0.0), SignalDef("b", "binary", default=False),
               SignalDef("m", "analog", "noUnits", "", 0)]
    FAULTS = []
    DEFAULTS = {}

    def _step(self, h):
        pass

    def _publish(self):
        pass


def test_every_object_type_supports_cov_detection():
    asyncio.run(_detection())                     # bacpypes3 objects need a running loop


async def _detection():
    m = _M({})
    bacnet_io.make_virtual_network("cov-vlan")
    app = bacnet_io.build_node({"name": "COV-T", "device_instance": 4019999, "mac": 99}, "cov-vlan", 5099)
    try:
        cmds, _p = bacnet_io.add_command_points(app, m, [
            {"object": "analog-value,1", "name": "AV cmd", "input": "cmd_a"},
            {"object": "analog-output,1", "name": "AO cmd", "input": "cmd_a"},
            {"object": "binary-value,1", "name": "BV cmd", "input": "cmd_b"},
            {"object": "binary-output,1", "name": "BO cmd", "input": "cmd_b"},
            {"object": "multi-state-value,1", "name": "MV cmd", "input": "cmd_m", "states": ["A", "B", "C"]}])
        mons = bacnet_io.add_monitor_points(app, m, [
            {"object": f"{k},2", "name": f"{k} mon", "signal": s, **({"states": ["A", "B", "C"]} if "multi" in k else {})}
            for k, s in (("analog-input", "a"), ("analog-value", "a"), ("analog-output", "a"),
                         ("binary-input", "b"), ("binary-value", "b"), ("multi-state-value", "m"),
                         ("multi-state-input", "m"))])
        for pt in cmds + mons:
            det = pt.obj._cov_criteria(pt.obj)                  # what a SubscribeCOV builds
            assert det is not None, pt.name
        m.signals.update(a=55.5, b=True, m=2)
        bacnet_io.update_monitors(m, mons)                     # value changes with COV detection bound
        m.signals.update(a=60.0, b=False, m=1)
        bacnet_io.update_monitors(m, mons)
    finally:
        app.close()


def test_cov_subscriptions_over_the_network_keep_the_host_running():
    asyncio.run(_cov())


async def _cov():
    cfg = load_host_config("configs/station-1.yaml")
    cfg["instances"] = [i for i in cfg["instances"] if i["name"] in ("WX-1", "SF-1-VFD", "CHP-1")]
    cfg["host"]["speed"] = 20.0
    host = Host(cfg, demo=True)
    task = asyncio.create_task(host.run())
    try:
        await asyncio.sleep(2.0)
        client = host.mocks[0].app
        vfd = Address(host.unit("SF-1-VFD").address)
        chp = host.unit("CHP-1")
        got = {}
        for name, addr, obj in (("vfd AV1", vfd, "analog-value,1"),
                                ("CH-1 MSV1", Address(chp.facets[0].address), "multi-state-value,1"),
                                ("CH-3 MSI", Address(chp.facets[2].address), "multi-state-input,10100")):
            async with client.change_of_value(addr, ObjectIdentifier(obj), lifetime=60) as scm:
                values = []
                end = asyncio.get_running_loop().time() + 8.0
                while asyncio.get_running_loop().time() < end and len(values) < 3:
                    try:
                        pid, val = await asyncio.wait_for(scm.get_value(), 2.0)
                        if str(pid) == "present-value":
                            values.append(val)
                    except asyncio.TimeoutError:
                        pass
                got[name] = values
            assert not task.done(), f"host stopped during the {name} subscription: {task.exception()!r}"
        assert len(got["vfd AV1"]) >= 2                      # initial value + changes while the drive ramps
        assert got["CH-1 MSV1"] and got["CH-3 MSI"]           # multi-state subscriptions accepted
    finally:
        task.cancel()
        host.close()
