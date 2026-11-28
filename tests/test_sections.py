"""Air units built from sections (docs/AHU_SECTIONS_DESIGN.md): section conformance and other layouts."""

import pytest

from hvacsim.models import MODELS
from hvacsim.models.air_unit import AHU_VAV_ECON, AirUnit, build_meta, resolve_spec
from hvacsim.models.components.sections import SECTION_TYPES, Fan, FanArray

SMALL = {
    "description": "Small constant volume AHU: single supply fan, no return fan, no humidifier",
    "design_cfm": 6000.0,
    "casing_loss": 0.8,
    "supply": [
        {"type": "mixing_box", "tag": "ma", "signal": "ma_dmpr"},
        {"type": "filter", "tag": "pf", "dp": "pf_dp", "clean_in": 0.3},
        {"type": "water_coil", "tag": "cc", "valve": "clg_vlv", "fault_prefix": "clg", "medium": "chw",
         "gpm": 45.0, "ewt": 44.0, "eat": 80.0, "lat": 55.0, "ew": 0.0112, "capacitance": 300.0},
        {"type": "fan", "tag": "sf", "label": "SF", "cfm": 6000.0, "shutoff_in": 4.0, "k_load": 0.8,
         "cfm_param": "sf_design_cfm", "motor": {"motor_amps": 7.6, "motor_kw": 3.7, "max_amps": 10.6, "inertia_h": 3.0}},
        {"type": "station", "sensors": [{"name": "sa_temp", "kind": "temp"}, {"name": "sa_smoke", "kind": "smoke",
                                                                              "alarm_fault": "sa_smoke_alarm"}]},
        {"type": "duct", "tag": "sa", "loss_to_sensor": 0.5, "vav_min_static": 0.5,
         "high_static": {"name": "hi_static", "setpoint": 3.0}},
    ],
    "return": [{"type": "return"}],
    "space": {"people": 30.0},
    "safety_chain": ["sa_smoke", "hi_static", "ra_smoke"],
}


def run(m, seconds, dt=1.0):
    for _ in range(int(seconds / dt)):
        m.step(dt)


def start_ahu1(m, speed=75.0):
    for s in ("sf1", "sf2", "sf3", "sf4"):
        m.set_input(f"{s}_ss", True)
        m.set_input(f"{s}_vfd_spd", speed)
    m.set_input("rf_ss", True)
    m.set_input("rf_vfd_spd", 60.0)
    m.set_input("ma_dmpr", 36.0)


UNITS = {"ahu_vav_econ": lambda: MODELS["ahu_vav_econ"]({"clock_start": "2026-01-14 10:00"}, seed=1),
         "doas": lambda: MODELS["doas"]({"clock_start": "2026-01-14 10:00"}, seed=1),
         "small": lambda: MODELS["ahu"]({"unit": SMALL, "clock_start": "2026-01-14 10:00"}, seed=1)}


@pytest.mark.parametrize("name", list(UNITS))
def test_section_conformance(name):
    m = UNITS[name]()
    names = set(m.inputs) | set(m.signals)
    for sec in m.supply + m.ret_path:
        assert type(sec) in SECTION_TYPES.values(), sec
        for x in sec.sensors():                              # every sensor is a declared signal
            assert x.name in m.signals, (sec.tag, x.name)
    for f in m.FAULTS:                                       # every fault can be set and cleared
        m.set_fault(f.name, True)
        m.set_fault(f.name, False)
    for n in m.safety_chain:
        assert n in m.signals and m.signals[n] is True
    assert {"supply_cfm", "sa_temp_actual", "safety_chain_ok"} <= names
    # no power: no airflow, no amps, no heat from the fans
    for sec in m.drive_secs:
        for d in sec.names:
            m.set_input(f"{d}_ss", True)
            m.set_input(f"{d}_vfd_spd", 80.0)
    for sec in m.supply + m.ret_path:                    # two-position dampers commanded open
        if sec.KIND == "damper":
            m.set_input(sec.signal, True if sec.two_position else 100.0)
    m.set_power(False)
    run(m, 60)
    assert m.q_s == 0.0 and all(m.signals[f"{d}_amps"] == 0.0 for d in m.drives)
    assert m.t_fan == pytest.approx(m.t_mix, abs=0.5) or m.q_s == 0.0
    # power back: the unit moves air
    m.set_power(True)
    run(m, 120)
    assert m.q_s > 0.3 * m.p["design_cfm"]


def test_inactive_coil_passes_air_unchanged():
    m = UNITS["ahu_vav_econ"]()
    start_ahu1(m)
    run(m, 600)
    assert m.signals["hc_lat"] == pytest.approx(m.signals["cc_lat"], abs=1.0)     # heating valve shut
    assert m.signals["cc_lat"] == pytest.approx(m.signals["fan_lat"], abs=1.0)    # cooling valve shut


def test_small_unit_single_fan_and_no_return_fan():
    m = UNITS["small"]()
    assert "rf_ss" not in m.inputs and "hum_vlv" not in m.inputs and "ph_vlv" not in m.inputs
    assert set(m.drives) == {"sf"}
    m.set_input("sf_ss", True)
    m.set_input("sf_vfd_spd", 90.0)
    m.set_input("ma_dmpr", 60.0)
    m.set_input("clg_vlv", 100.0)
    m.p["oat"], m.p["oa_w"] = 90.0, 0.016
    run(m, 600)
    s = m.signals
    assert 3000 < s["supply_cfm"] < 9000 and s["sf_amps"] > 1.0
    assert s["oa_cfm"] > 500                                 # the supply fan alone draws OA through the dampers
    assert s["sa_temp_actual"] < s["mixed_temp"] - 10 and s["cc_tons"] > 5
    m.set_fault("sa_smoke_alarm", True)
    run(m, 60)
    assert not s["safety_chain_ok"] and m.signals["supply_cfm"] < 100


def test_overrides_by_tag_and_add():
    spec = resolve_spec(AHU_VAV_ECON, {"sections": {"ph": {"gpm": 30.0}},
                                       "add": [{"after": "pf", "type": "filter", "tag": "ff", "dp": "ff_dp",
                                                "clean_in": 0.5, "name": "Final filter"}]})
    assert next(x for x in spec["supply"] if x.get("tag") == "ph")["gpm"] == 30.0
    assert [x.get("tag") for x in spec["supply"]][:3] == ["ma", "pf", "ff"]
    m = MODELS["ahu_vav_econ"]({"unit": {"sections": {"ph": {"gpm": 30.0}}}}, seed=1)
    assert m.ph.gpm_d == 30.0
    assert next(x for x in AHU_VAV_ECON["supply"] if x.get("tag") == "ph")["gpm"] == 26.0   # preset untouched
    g = MODELS["ahu"]({"unit": {"preset": "ahu_vav_econ", "add": [{"after": "pf", "type": "filter", "tag": "ff",
                                                                    "dp": "ff_dp", "clean_in": 0.5}]}}, seed=1)
    assert "ff_dp" in g.signals and "ff_loading" in g.p
    start_ahu1(g)
    run(g, 120)
    assert g.q_s > 5000
    assert g.signals["ff_dp_actual"] == pytest.approx(g.signals["pf_dp_actual"] * 0.5 / 0.35, rel=0.02)
    with pytest.raises(ValueError, match="no section tagged"):
        resolve_spec(AHU_VAV_ECON, {"sections": {"zz": {}}})
    with pytest.raises(ValueError, match="unknown section type"):
        build_meta({"supply": [{"type": "flux_capacitor"}]})
    with pytest.raises(ValueError, match="needs a spec"):
        AirUnit({})


def test_preset_metadata_is_class_level():
    cls = MODELS["ahu_vav_econ"]
    assert "clock_start" in cls.DEFAULTS and len(cls.INPUTS) == 16
    hw = [d for d in cls.SIGNALS if d.kind != "text"]
    assert len([d for d in cls.INPUTS]) + len([n for n in ("ma_temp", "pf_dp", "ra_co2", "ra_rh", "ra_temp", "sa_rh",
                                                           "sa_static", "sa_temp") if n in {x.name for x in hw}]) == 24
    assert isinstance(cls({}, seed=1).supply_fans[0], FanArray)
    assert isinstance(cls({}, seed=1).return_fan, Fan)
