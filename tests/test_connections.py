"""Connections between units (hvacsim/connections.py, docs/AHU_SECTIONS_DESIGN.md section 5)."""

import logging
from types import SimpleNamespace

import pytest

from hvacsim import connections
from hvacsim.models import MODELS
from hvacsim.models.chw_plant import ChwPlant
from hvacsim.models.hw_plant import HwPlant

CLOCK = "2026-01-14 10:00"


def unit(name, model, **cfg):
    return SimpleNamespace(name=name, cfg=cfg, model=model)


def plants():
    return (unit("CHP-1", ChwPlant({"clock_start": CLOCK, "sensor_noise": 0.0}, seed=1)),
            unit("HWP-1", HwPlant({"clock_start": CLOCK, "sensor_noise": 0.0}, seed=1)))


def ahu(**params):
    return MODELS["ahu_vav_econ"]({"clock_start": CLOCK, **params}, seed=1)


def test_unit_level_keys_feed_every_coil_of_that_medium():
    chp, hwp = plants()
    a = unit("AHU-1", ahu(), chw_from="CHP-1", chw_branch="EAST", hw_from="HWP-1", hw_branch="WEST")
    units = [a, chp, hwp]
    connections.link_all(units, connections.lookup_in(units))
    assert [x["name"] for x in chp.model.water_loads] == ["AHU-1"]
    assert [(x["conn"].label.split()[0], x["branch"]["tag"]) for x in hwp.model.loads] == [("ph", "WEST"), ("hc", "WEST")]
    assert a.model.hw_plant is hwp.model and a.model.chw_plant is chp.model
    assert [u.name for u in units] == ["AHU-1", "CHP-1", "HWP-1"]          # air units step before the plants
    west = next(b for b in hwp.model.branches if b["tag"] == "WEST")
    assert hwp.model.connected_mbh(west) == pytest.approx(10 * (26 + 26))


def test_a_coil_can_name_its_own_plant_branch():
    chp, hwp = plants()
    m = ahu(unit={"sections": {"hc": {"from": "HWP-1", "branch": "WEST"}}})
    a = unit("AHU-1", m, hw_from="HWP-1", hw_branch="EAST")
    units = [a, chp, hwp]
    connections.link_all(units, connections.lookup_in(units))
    where = {x["conn"].label.split()[0]: x["branch"]["tag"] for x in hwp.model.loads}
    assert where == {"ph": "EAST", "hc": "WEST"}
    # each coil reads its own branch's supply
    for x in hwp.model.loads:
        x["conn"].set_supply(150.0 if x["branch"]["tag"] == "EAST" else 120.0, 100.0)
    assert m.coils[0].supply()[0] == 150.0 and m.coils[2].supply()[0] == 120.0


def test_plants_see_every_kind_through_one_interface():
    chp, hwp = plants()
    vav = MODELS["vav_rh"]({}, seed=1)
    uh = MODELS["hw_unit_heater"]({}, seed=1)
    units = [unit("VAV-1", vav, hw_from="HWP-1"), unit("UH-1", uh, hw_from="HWP-1"), hwp]
    connections.link_all(units, connections.lookup_in(units))
    assert sorted(x["kind"] for x in hwp.model.loads) == ["uh", "vav"]
    for x in hwp.model.loads:
        c = x["conn"]
        assert c.design_gpm() > 0 and c.flow() >= 0 and c.return_t() > 0
        c.set_supply(155.0, 80.0)
    assert vav.p["hw_supply_temp"] == 155.0 and uh.p["hw_dp_pct"] == 80.0
    assert vav.hw_plant is hwp.model


def test_missing_plant_warns_and_keeps_fixed_parameters(caplog):
    m = ahu()
    units = [unit("AHU-1", m, chw_from="CHP-9")]
    with caplog.at_level(logging.WARNING, logger="hvacsim"):
        connections.link_all(units, connections.lookup_in(units))
    assert "CHP-9" in caplog.text and "fixed CHW supply" in caplog.text
    assert m.coils[1].supply()[0] == 44.0 and m.coils[1].conn.plant is None


def test_configuration_errors():
    chp, hwp = plants()
    uh = MODELS["hw_unit_heater"]({}, seed=1)
    units = [unit("UH-1", uh, chw_from="CHP-1"), chp, hwp]
    with pytest.raises(SystemExit, match="has no chilled water coil"):
        connections.link_all(units, connections.lookup_in(units))
    units = [unit("AHU-1", ahu(), chw_from="HWP-1"), chp, hwp]
    with pytest.raises(SystemExit, match="must name a chw_plant"):
        connections.link_all(units, connections.lookup_in(units))
    units = [unit("AHU-1", ahu(), hw_from="HWP-1", hw_branch="NORTH"), chp, hwp]
    with pytest.raises(SystemExit, match="NORTH"):
        connections.link_all(units, connections.lookup_in(units))
    units = [unit("VAV-1", MODELS["vav_rh"]({}, seed=1), served_by="AHU-9")]
    with pytest.raises(SystemExit, match="served_by"):
        connections.link_all(units, connections.lookup_in(units))
