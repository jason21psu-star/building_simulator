"""DOAS-1: 100 % outdoor air with an energy wheel (docs/AHU_SECTIONS_DESIGN.md section 7; values (A))."""

import pytest
import yaml

from hvacsim import psychro
from hvacsim.models import MODELS

PA = psychro.p_atm(0)


def doas(oat=50.0, rh=50.0, faults=(), **params):
    m = MODELS["doas"]({"clock_start": "2026-07-14 10:00", "oat": oat, "oa_w": psychro.w_from_rh(oat, rh, PA),
                        **params}, seed=1)
    for f in faults:
        m.set_fault(f, True)
    return m


def run(m, seconds, dt=1.0):
    for _ in range(int(seconds / dt)):
        m.step(dt)


def start(m, sf=80.0, ef=72.0, whl=100.0, staged=True, supply=True, exhaust=True):
    I = m.inputs
    I["oa_dmpr"], I["ea_dmpr"] = True, True
    I["whl_ss"], I["whl_vfd_spd"] = True, whl
    I["ef_ss"], I["ef_vfd_spd"] = exhaust, ef
    if staged:
        run(m, 70)
    I["sf_ss"], I["sf_vfd_spd"] = supply, sf


def test_points_list_37():
    t = yaml.safe_load(open("configs/templates/doas.yaml"))
    m = doas()
    assert len([c for c in t["commands"] if c["object"].startswith("analog-output")]) == 6
    assert len([c for c in t["commands"] if c["object"].startswith("binary-output")]) == 5
    w = t["controller"]["writes"]
    assert len([x for x in w if x["demo_object"].startswith("analog")]) == 18
    assert len([x for x in w if x["demo_object"].startswith("binary")]) == 8
    names = set(m.inputs) | set(m.signals)
    assert all(c["input"] in names for c in t["commands"]) and all(x["signal"] in names for x in w)
    assert m.safety_chain == ["frz_stat", "sa_smoke"]


def test_summer_dehumidification_and_reheat():
    m = doas(92.0, 55.0)
    start(m)
    m.inputs["clg_vlv"], m.inputs["rh_vlv"] = 100.0, 40.0
    run(m, 900)
    s = m.signals
    assert 3500 < s["supply_cfm"] < 5500 and s["oa_flow"] == pytest.approx(s["supply_cfm"], abs=80)
    assert s["whl_lat"] < 92.0 - 0.5 * (92.0 - s["ea_temp"])        # the wheel pre-cools the outdoor air
    assert s["clg_lat"] < 56.0 and s["sa_dewpoint"] < 55.0 and s["clg_tons"] > 8.0
    assert s["sa_temp"] > s["clg_lat"] + 3.0 and s["rhc_mbh"] > 5.0
    assert s["oa_dmpr_es"] and s["ea_dmpr_es"] and s["whl_rot"] and s["safety_chain_ok"]


def test_wheel_effectiveness_falls_with_speed():
    effs = {}
    for whl in (100.0, 40.0, 15.0):
        m = doas(20.0, 60.0)
        start(m, whl=whl)
        run(m, 300)
        effs[whl] = m.signals["whl_eff_s"]
        assert m.signals["whl_rpm"] == pytest.approx(20.0 * max(whl, 20.0) / 100.0, abs=1.5)   # 12 Hz minimum
    assert effs[100.0] > effs[40.0] > effs[15.0] > 0
    assert 70.0 < effs[100.0] < 90.0


def test_end_switches_prove_after_the_stroke():
    m = doas(faults=("ea_dmpr_es_failed_open",))
    m.inputs["oa_dmpr"], m.inputs["ea_dmpr"] = True, True
    run(m, 20)
    assert not m.signals["oa_dmpr_es"]
    run(m, 60)
    assert m.signals["oa_dmpr_es"] and not m.signals["ea_dmpr_es"] and m.signals["ea_dmpr_pos"] == 100.0
    m.set_fault("oa_actuator_failed", True)                        # springs closed
    run(m, 30)
    assert m.signals["oa_dmpr_pos"] == 0.0 and not m.signals["oa_dmpr_es"]


def test_building_pressure_follows_the_fan_balance():
    m = doas()
    start(m, supply=False)
    run(m, 120)
    assert m.signals["building_p"] < -0.05                          # exhaust only: negative
    m = doas()
    start(m, exhaust=False)
    run(m, 200)
    relief = m.signals["ea_cfm"]
    assert m.signals["building_p"] > 0.05 and relief > 300          # supply only: positive, relieving out the EA path
    m.inputs["ea_dmpr"] = False
    run(m, 120)
    assert m.signals["building_p"] > 0.1 and m.signals["ea_cfm"] < 0.3 * relief


def test_frost_freezestat_and_frozen_preheat_at_minus_10():
    m = doas(-10.0, 70.0)
    m.space.wz = 0.0075                                              # humid building
    start(m)                                                         # preheat valve left closed
    run(m, 300)
    assert m.signals["whl_frost"] > 5 and m.signals["ex_lat"] < 20.0
    run(m, 300)
    assert m.signals["phc_frozen"]                                   # stagnant water in the preheat coil froze
    assert not m.signals["frz_stat"] and m.signals["frz_tripped"]   # no frost control: the freezestat trips
    assert m.signals["sf_freq"] < 5 and m.signals["ef_freq"] < 5    # the chain stops SF and EF ...
    assert m.signals["whl_rot"]                                      # ... but not the wheel


def test_preheat_prevents_frost_at_minus_5():
    m = doas(-5.0, 70.0)
    m.space.wz = 0.0075
    m.inputs["ph_vlv"] = 70.0                                        # 2-10 V: 70 % of 10 V = 62 % open
    start(m)
    run(m, 1200)
    s = m.signals
    assert 5.0 < s["ph_lat"] < 25.0 and s["phc_mbh"] > 50.0 and s["phc_gpm"] > 1.0
    assert s["ex_lat"] > 20.0 and s["whl_frost"] == 0 and s["frz_stat"] and not s["frz_tripped"]
    assert s["whl_lat"] > s["ph_lat"] + 25.0                         # the wheel still does most of the work


def test_preheat_fails_open():
    m = doas(-5.0, 70.0, faults=("ph_actuator_failed",))
    start(m)
    run(m, 600)
    assert m.signals["ph_vlv_pos"] > 95 and m.signals["ph_lat"] > 15.0
    m = doas(-5.0, 70.0, faults=("ph_wire_broken",))
    m.inputs["ph_vlv"] = 20.0
    start(m)
    run(m, 600)
    assert m.signals["ph_vlv_pos"] < 1 and m.signals["ph_lat"] < 0.0  # a broken wire is 0 V: closed


def test_forced_frost_then_defrost_by_stopping_the_wheel():
    m = doas(30.0, 60.0, faults=("whl_frosting",))
    start(m)
    run(m, 900)
    s = m.signals
    frost, eff = s["whl_frost"], s["whl_eff_s"]
    assert frost > 30 and eff < 70
    m.set_fault("whl_frosting", False)
    m.inputs["whl_ss"] = False
    run(m, 600)
    assert m.signals["whl_frost"] < frost - 30


def test_wheel_faults():
    ok = doas(20.0, 60.0)
    start(ok)
    run(ok, 200)
    m = doas(20.0, 60.0, faults=("whl_belt_broken",))
    start(m)
    run(m, 200)
    s = m.signals
    assert not s["whl_rot"] and s["whl_eff_s"] == 0.0 and s["whl_amps"] < ok.signals["whl_amps"] - 0.15
    assert s["whl_lat"] == pytest.approx(s["ph_lat"], abs=0.5) and s["whl_lat"] < 30.0   # no recovery
    m = doas(faults=("whl_cross_leak",))
    m.space.co2 = 1200.0
    start(m)
    run(m, 200)
    leak = m.co2_sa
    m2 = doas()
    m2.space.co2 = 1200.0
    start(m2)
    run(m2, 200)
    assert leak > m2.co2_sa + 20


def test_layout_for_the_page():
    import json
    m = doas()
    L = json.loads(m.signals["layout"])
    assert [s["type"] for s in L["supply"]][:5] == ["damper", "filter", "water_coil", "station", "energy_wheel"]
    assert [r["type"] for r in L["return"]] == ["exhaust_air", "filter", "fan", "damper"]
    assert not L["mixing"] and L["drives"] == {"whl": "Wheel", "sf": "SF", "ef": "EF"}
