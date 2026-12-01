"""A unit whose simulation step fails is stopped and shown on the page; every other unit keeps time with the host."""

import asyncio
import logging

import pytest

from hvacsim.config import load_host_config
from hvacsim.runner import Host


def station(names=None):
    cfg = load_host_config("configs/station-1.yaml")
    if names:
        cfg["instances"] = [i for i in cfg["instances"] if i["name"] in names]
    return Host(cfg, demo=True, demo_controllers=False)


def test_a_failing_unit_is_shown_as_stopped_and_recovers(caplog):
    asyncio.run(_failing_unit(caplog))


async def _failing_unit(caplog):
    host = station(["WX-1", "UH-1-SIM", "UH-2-SIM"])
    try:
        uh1, uh2 = host.unit("UH-1-SIM"), host.unit("UH-2-SIM")
        host.step(1.0)
        assert uh1.summary()["stopped"] is None

        good_step = uh1.model.step
        def broken(dt):
            raise ZeroDivisionError("float division by zero")
        uh1.model.step = broken
        caplog.set_level(logging.ERROR, logger="hvacsim")
        for _ in range(5):
            host.step(1.0)
        stopped = uh1.summary()["stopped"]
        assert stopped == {"error": "ZeroDivisionError: float division by zero", "since": 2.0}
        assert sum("simulation step failed" in r.message for r in caplog.records) == 1     # logged once
        assert any("SIMULATION STOPPED" in e["text"] for e in uh1.events)
        # the rest of the host keeps running
        assert uh2.summary()["stopped"] is None
        assert uh2.model.sim_time == pytest.approx(host.sim_time)
        assert uh1.model.sim_time == pytest.approx(1.0)                                     # frozen
        # the page: unit state and overview card
        assert host.unit("UH-1-SIM").state()["unit"]["stopped"]["error"].startswith("ZeroDivisionError")
        card = next(x for x in host.overview()["units"] if x["name"] == "UH-1-SIM")
        assert card["stopped"] == stopped

        uh1.model.step = good_step
        host.step(1.0)
        assert uh1.summary()["stopped"] is None
        assert uh1.events[0]["text"] == "simulation running again"
    finally:
        host.close()


def test_every_unit_keeps_time_with_the_host():
    asyncio.run(_clocks())


async def _clocks():
    host = station()
    try:
        for _ in range(120):
            host.step(0.5)
        assert host.sim_time == pytest.approx(60.0)
        for u in host.units:
            assert u.summary()["stopped"] is None, (u.name, u.step_error)
            assert u.model.sim_time == pytest.approx(host.sim_time, abs=1e-6), u.name
    finally:
        host.close()
