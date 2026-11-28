"""Page navigation: display order, systems, overview values (hvacsim/navigation.py, docs/NAVIGATION_DESIGN.md)."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from hvacsim import navigation
from hvacsim.config import load_host_config
from hvacsim.navigation import Navigation, NavigationError

STATION_ORDER = ["WX-1", "GEN-PLANT-1", "CHP-1", "HWP-1", "AHU-1", "DOAS-1", "VAV-1", "VAV-2", "VAV-3", "VAV-4",
                 "VAV-5", "VAV-6", "UH-1-SIM", "UH-2-SIM", "SF-1-VFD", "SF-2-VFD", "SF-3-VFD", "SF-4-VFD"]


def u(name, type_, **cfg):
    return SimpleNamespace(name=name, cfg=cfg, model=SimpleNamespace(TYPE=type_))


def station_units():
    """Station 1 as instances in config file order (the step order is different)."""
    cfg = load_host_config("configs/station-1.yaml")
    return [u(i["name"], i["equipment"]["type"], **{k: i[k] for k in ("served_by", "system", "oa_from", "space_of") if k in i})
            for i in cfg["instances"]], cfg


def test_the_navigation_file_matches_the_built_in_defaults():
    _, cfg = station_units()
    assert cfg["navigation"] == navigation.check_categories(navigation.DEFAULT_CATEGORIES)


def test_station_1_order_and_systems():
    units, cfg = station_units()
    units_step_order = sorted(units, key=lambda x: x.name == "DOAS-1", reverse=True)   # order doesn't matter
    nav = Navigation(units_step_order, cfg["navigation"], {x.name: i for i, x in enumerate(units)})
    assert nav.order == STATION_ORDER
    assert [(s["name"], s["head"], len(s["units"])) for s in nav.systems] == [
        ("WX-1", "WX-1", 1), ("GEN-PLANT-1", "GEN-PLANT-1", 1), ("CHP-1", "CHP-1", 1), ("HWP-1", "HWP-1", 1),
        ("AHU-1", "AHU-1", 7), ("DOAS-1", "DOAS-1", 1), ("Unit heaters", None, 2), ("Drives", None, 4)]
    assert nav.info("VAV-3") == {"category": "Zones", "system": "AHU-1", "parent": "AHU-1", "children": [],
                                 "links": {}}
    assert nav.info("DOAS-1") == {"category": "Air", "system": "DOAS-1", "parent": None, "children": [],  # own system
                                  "links": {"supply_to": "AHU-1", "exhaust_from": "AHU-1"}}
    assert nav.info("AHU-1")["children"] == STATION_ORDER[6:12] and nav.info("AHU-1")["links"] == {"inlet_from": "DOAS-1"}
    assert nav.info("SF-2-VFD")["system"] == "Drives" and nav.info("SF-2-VFD")["parent"] is None


def test_units_list_moves_and_pins_order():
    units, _ = station_units()
    cats = navigation.check_categories(navigation.DEFAULT_CATEGORIES)
    cats[2]["units"] = ["UH-2-SIM", "DOAS-1"]                 # Air: UH-2 first, then DOAS-1, then the rest
    nav = Navigation(units, cats)
    assert nav.order[4:7] == ["UH-2-SIM", "DOAS-1", "AHU-1"]
    assert nav.category["UH-2-SIM"] == "Air"
    # UH-1 is now the only standalone unit heater: its own system, not "Unit heaters"
    assert nav.system["UH-1-SIM"] == "UH-1-SIM" and nav.system["UH-2-SIM"] == "UH-2-SIM"


def test_system_key_overrides():
    units = [u("AHU-1", "ahu_vav_econ"), u("VAV-1", "vav_rh", served_by="AHU-1"),
             u("SF-1", "vfd_fan", system="AHU-1"), u("SF-2", "vfd_fan", system="AHU-1"),
             u("UH-1", "hw_unit_heater", system="Lab bench"), u("AHU-2", "ahu_vav_econ")]
    nav = Navigation(units)
    sys = {s["name"]: s for s in nav.systems}
    assert sys["AHU-1"]["units"] == ["AHU-1", "VAV-1", "SF-1", "SF-2"]     # head, then category order
    assert sys["Lab bench"] == {"name": "Lab bench", "head": None, "units": ["UH-1"]}
    assert sys["AHU-2"]["units"] == ["AHU-2"]                               # AHUs never share a system
    assert nav.parent["SF-1"] == "AHU-1"


def test_unknown_types_go_last_and_unknown_names_warn(caplog):
    units = [u("X-1", "mystery"), u("WX-1", "weather_station")]
    cats = [{"name": "Site", "types": ["weather_station"], "units": ["NOPE-1"]}]
    with caplog.at_level("WARNING", logger="hvacsim"):
        nav = Navigation(units, cats)
    assert nav.order == ["WX-1", "X-1"] and nav.category["X-1"] == "Other"
    assert "NOPE-1" in caplog.text


def test_bad_navigation_files(tmp_path):
    for body, msg in [("categories: []", "non-empty"), ("categories: [{types: [vav_rh]}]", "needs a name"),
                      ("categories: [{name: A}, {name: a}]", "twice"), ("categories: [{name: A, colour: red}]", "unknown keys")]:
        (tmp_path / "navigation.yaml").write_text(body)
        with pytest.raises(NavigationError, match=msg):
            navigation.load({}, tmp_path)
    with pytest.raises(NavigationError, match="not found"):
        navigation.load({"web": {"navigation": "missing.yaml"}}, tmp_path)
    (tmp_path / "navigation.yaml").unlink()
    assert navigation.load({}, tmp_path)[0]["name"] == "Site"              # no file: the defaults
    units = [u("A", "vav_rh", system="B"), u("B", "vav_rh", system="A")]
    with pytest.raises(NavigationError, match="loop"):
        Navigation(units)


def test_key_values_format():
    m = SimpleNamespace(signals={"t": 55.234, "q": 18432.0, "occ": False, "run": True, "flt": False}, KEY=(
        ("t", "SAT", "°F", 1), ("q", "", "cfm", 0), ("occ", "", "occupied|unoccupied", 0),
        ("run", "fan", "", 0), ("flt", "", "FAULTED|", 0), ("gone", "x", "", 0)))
    vals = navigation.key_values(m, navigation.key_spec(m, {}))
    assert vals == [{"label": "SAT", "text": "55.2 °F"}, {"label": "", "text": "18,432 cfm"},
                    {"label": "", "text": "unoccupied"}, {"label": "fan", "text": "ON"}]
    spec = navigation.key_spec(m, {"overview": [{"signal": "q", "label": "supply", "units": "cfm", "digits": 0}]})
    assert navigation.key_values(m, spec) == [{"label": "supply", "text": "18,432 cfm"}]


def test_host_state_and_overview_api():
    asyncio.run(_host())


async def _host():
    from hvacsim.runner import Host
    host = Host(load_host_config("configs/station-1.yaml"), demo=True, demo_controllers=False)
    try:
        host.step(2.0)
        h = host.host_state()
        assert [x["name"] for x in h["units"]] == STATION_ORDER
        assert h["units"][6]["system"] == "AHU-1" and h["units"][6]["parent"] == "AHU-1"
        assert [s["name"] for s in h["systems"]][-2:] == ["Unit heaters", "Drives"]
        host.unit("VAV-2").model.set_fault(next(iter(host.unit("VAV-2").model.faults)), True)
        o = host.overview()
        json.dumps(o)
        assert [x["name"] for x in o["units"]] == STATION_ORDER and "units" not in o["host"]
        by = {x["name"]: x for x in o["units"]}
        assert by["VAV-2"]["active_faults"] == 1 and len(by["VAV-2"]["faults"]) == 1
        for n in STATION_ORDER:
            assert by[n]["key"], n                                          # every unit has key values
        assert any(k["text"].endswith("°F") for k in by["AHU-1"]["key"])
    finally:
        host.close()
