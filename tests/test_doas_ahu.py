"""DOAS-1 into AHU-1: ducted inlet, oa_from, space_of (docs/AHU_SECTIONS_DESIGN.md section 6)."""

from types import SimpleNamespace

import pytest

from hvacsim import connections, psychro
from hvacsim.config import load_host_config
from hvacsim.models import MODELS

INLET = {"add": [{"after": "ma", "type": "ducted_inlet", "tag": "doas", "signal": "doas_dmpr",
                  "end_switch": "doas_dmpr_es", "temp": "doas_temp", "c_open": 11200}]}


def pair(oat=90.0, rh=45.0, inlet=True, space_of=True):
    common = {"clock_start": "2026-07-14 10:00", "oat": oat, "oa_w": psychro.w_from_rh(oat, rh, psychro.p_atm(0))}
    ahu = MODELS["ahu_vav_econ"]({**common, **({"unit": INLET} if inlet else {})}, seed=1)
    doas = MODELS["doas"](common, seed=2)
    units = [SimpleNamespace(name="AHU-1", cfg={"oa_from": "DOAS-1"}, model=ahu),
             SimpleNamespace(name="DOAS-1", cfg={"space_of": "AHU-1"} if space_of else {}, model=doas)]
    connections.link_all(units, connections.lookup_in(units))
    return ahu, doas, units


def run(units, seconds):
    for _ in range(int(seconds)):
        for u in units:
            u.model.step(1.0)


def start(ahu, doas, units, inlet_open=True, doas_ex=True):
    for s in ("sf1", "sf2", "sf3", "sf4"):
        ahu.set_input(f"{s}_ss", True)
        ahu.set_input(f"{s}_vfd_spd", 75.0)
    ahu.set_input("rf_ss", True)
    ahu.set_input("rf_vfd_spd", 60.0)
    ahu.set_input("ma_dmpr", 20.0)                     # economizer OA damper at its minimum (closed)
    ahu.set_input("clg_vlv", 80.0)
    ahu.set_input("doas_dmpr", inlet_open)
    I = doas.inputs
    I["oa_dmpr"] = I["ea_dmpr"] = True
    I["whl_ss"], I["whl_vfd_spd"], I["clg_vlv"] = True, 100.0, 100.0
    I["ef_ss"], I["ef_vfd_spd"] = doas_ex, 72.0
    run(units, 60)
    I["sf_ss"], I["sf_vfd_spd"] = True, 80.0
    run(units, 400)


def test_links_and_step_order():
    ahu, doas, units = pair()
    assert ahu.inlets[0].source is doas and doas.feeds is ahu.inlets[0]
    assert doas.space_owner is ahu and ahu.exhausters == [doas]
    assert [u.name for u in units] == ["DOAS-1", "AHU-1"]                  # the DOAS steps first
    assert {"doas_dmpr", "doas_dmpr_es", "doas_temp", "doas_cfm"} <= set(ahu.inputs) | set(ahu.signals)


def test_doas_air_into_the_mixing_plenum():
    ahu, doas, units = pair()
    start(ahu, doas, units)
    a, d = ahu.signals, doas.signals
    assert 3000 < a["doas_cfm"] < 5500 and a["doas_cfm"] == pytest.approx(d["supply_cfm"], abs=1)
    assert a["doas_dmpr_es"] and a["doas_temp"] == pytest.approx(d["sa_temp_actual"], abs=1.5)
    # the mixed air is between the DOAS air and the return air, by airflow
    q_ra, q_d = max(0.0, ahu.mix.q_ra), a["doas_cfm"]
    q_oa = max(0.0, ahu.mix.q_oa)
    expect = (q_ra * ahu.return_air()[0] + q_d * doas.t_sa + q_oa * 90.0) / (q_ra + q_d + q_oa)
    assert a["mixed_temp"] == pytest.approx(expect, abs=1.0)
    assert a["return_cfm"] < a["supply_cfm"] - 2000                         # the DOAS air displaces return air
    # the DOAS exhaust draws from AHU-1's building: its exhaust air is AHU-1's zone air
    assert d["ea_temp"] == pytest.approx(ahu.return_air()[0], abs=0.5)
    assert d["building_p"] == pytest.approx(a["building_p"], abs=0.01)
    assert d["zone_temp"] == a["zone_temp"]


def test_closed_inlet_damper_deadheads_the_doas():
    ahu, doas, units = pair()
    start(ahu, doas, units, inlet_open=False)
    assert not ahu.signals["doas_dmpr_es"]
    assert doas.signals["supply_cfm"] < 600 and doas.signals["sa_static"] > 1.5
    assert ahu.signals["doas_cfm"] < 600


def test_doas_exhaust_lowers_the_building_pressure():
    ahu, doas, units = pair()
    start(ahu, doas, units, doas_ex=True)
    with_ex = ahu.signals["building_p"]
    ahu2, doas2, units2 = pair()
    start(ahu2, doas2, units2, doas_ex=False)
    assert ahu2.signals["building_p"] > with_ex + 0.03
    assert doas.signals["ea_cfm"] > 2500 and ahu.space_extra_outflow() == pytest.approx(doas.q_e)


def test_link_errors():
    ahu = MODELS["ahu_vav_econ"]({}, seed=1)
    doas = MODELS["doas"]({}, seed=1)
    units = [SimpleNamespace(name="AHU-1", cfg={"oa_from": "DOAS-1"}, model=ahu),
             SimpleNamespace(name="DOAS-1", cfg={}, model=doas)]
    with pytest.raises(SystemExit, match="ducted_inlet"):
        connections.link_all(units, connections.lookup_in(units))
    a1 = MODELS["ahu_vav_econ"]({"unit": INLET}, seed=1)
    a2 = MODELS["ahu_vav_econ"]({}, seed=1)
    units = [SimpleNamespace(name="AHU-1", cfg={"oa_from": "AHU-2"}, model=a1),
             SimpleNamespace(name="AHU-2", cfg={}, model=a2)]
    with pytest.raises(SystemExit, match="fixed outlet"):
        connections.link_all(units, connections.lookup_in(units))
    # a missing source: warned, the inlet gets no air
    a3 = MODELS["ahu_vav_econ"]({"unit": INLET}, seed=1)
    units = [SimpleNamespace(name="AHU-1", cfg={"oa_from": "DOAS-9"}, model=a3)]
    connections.link_all(units, connections.lookup_in(units))
    assert a3.inlets[0].source is None and a3.inlet_flow() == 0.0


def test_station_1_wiring():
    cfg = load_host_config("configs/station-1.yaml")
    ahu = next(i for i in cfg["instances"] if i["name"] == "AHU-1")
    doas = next(i for i in cfg["instances"] if i["name"] == "DOAS-1")
    assert ahu["oa_from"] == "DOAS-1" and doas["space_of"] == "AHU-1"
    assert (doas["device_instance"], doas["mac"], doas["controller"]["device_instance"]) == (4010021, 21, 240108)
    names = [c["name"] for c in ahu["commands"]]
    assert len(names) == 17 and names[-1] == "doas_dmpr"                  # the template's 16 + add_commands
    writes = [w["signal"] for w in ahu["controller"]["writes"]]
    assert len(writes) == 29 and writes[-2:] == ["doas_temp", "doas_dmpr_es"]
    assert ahu["monitor"][-1]["signal"] == "doas_cfm"
    m = MODELS[ahu["equipment"]["type"]](ahu["equipment"]["params"], seed=1)
    assert [s.KIND for s in m.supply][:3] == ["mixing_box", "ducted_inlet", "filter"]
