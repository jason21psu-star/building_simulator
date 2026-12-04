"""The BAS points file: object names the simulator looks up in the BAS (docs/BAS_POINTS_DESIGN.md)."""

import asyncio
import logging
import shutil

import pytest

from hvacsim import bas_points
from hvacsim.bas_points import PointsFile, PointsFileError
from hvacsim.config import load_host_config
from hvacsim.runner import Host, export_bas_points

HEADER = "unit,signal,object_name,object,description\n"
UNITS = ("WX-1", "UH-1", "UH-2")


def build(tmp_path, csv_text, units=UNITS):
    """A cut-down station 1 using the given points file (None: no file)."""
    cfg = load_host_config("configs/station-1.yaml")
    cfg["instances"] = [i for i in cfg["instances"] if i["name"] in units]
    if csv_text is None:
        cfg["host"].pop("bas_points")
    else:
        path = tmp_path / "points.csv"
        path.write_text(csv_text)
        cfg["host"]["bas_points"] = str(path)
    return Host(cfg, demo=True, demo_controllers=False)


def points(host, unit):
    return {p.signal: p for p in host.unit(unit).link.points}


def run(coro):
    return asyncio.run(coro)


def test_names_come_from_the_file_and_missing_rows_keep_their_base_name(tmp_path, caplog):
    async def go():
        caplog.set_level(logging.WARNING, logger="hvacsim")
        host = build(tmp_path, HEADER + "UH-1,fan_amps,UH1 Fan Amps,,\nUH-1,space_temp,,analog-value:3,\n")
        try:
            uh1, uh2 = points(host, "UH-1"), points(host, "UH-2")
            assert uh1["fan_amps"].object_name == "UH1 Fan Amps" and uh1["fan_amps"].in_points_file is True
            # object column: a fixed object ID instead of a name
            assert uh1["space_temp"].object_name is None
            assert str(uh1["space_temp"].fixed_objid[0]) == "analog-value" and uh1["space_temp"].fixed_objid[1] == 3
            # no row: base name, flagged, one warning
            assert uh2["fan_amps"].object_name == "fan_amps" and uh2["fan_amps"].in_points_file is False
            assert host.unit("UH-2").link.snapshot()["points"][0]["in_points_file"] is False
            warn = [r.message for r in caplog.records if "no row" in r.message]
            assert len(warn) == 1 and "UH-2 fan_amps" in warn[0] and "UH-1" not in warn[0]
        finally:
            host.close()
    run(go())


def test_no_file_means_base_names(tmp_path):
    """A BAS that doesn't use ALC's _1 names: no file, the template names as they are."""
    async def go():
        host = build(tmp_path, None)
        try:
            p = points(host, "UH-1")["fan_amps"]
            assert p.object_name == "fan_amps" and p.in_points_file is None
        finally:
            host.close()
    run(go())


def test_a_row_for_a_unit_not_on_the_host_is_skipped_with_a_warning(tmp_path, caplog):
    async def go():
        caplog.set_level(logging.WARNING, logger="hvacsim")
        host = build(tmp_path, HEADER + "UH-1,fan_amps,fan_amps_1,,\nCHP-1,ch1_chw_flow,ch1_chw_flow_1,,\n")
        try:
            assert any("not on this host are skipped: CHP-1" in r.message for r in caplog.records)
        finally:
            host.close()
    run(go())


def test_a_row_naming_no_signal_of_a_unit_on_the_host_stops_it(tmp_path):
    async def go():
        with pytest.raises(PointsFileError, match=r"row 2 \(UH-1, fan_amp\)"):
            build(tmp_path, HEADER + "UH-1,space_temp,zone_temp_1,,\nUH-1,fan_amp,fan_amps_1,,\n")
        # the failed host released its networks: a new one builds
        build(tmp_path, None).close()
    run(go())


@pytest.mark.parametrize("rows, message", [
    ("UH-1,fan_amps,,,\n", "needs an object_name or an object"),
    ("UH-1,fan_amps,a,,\nUH-1,fan_amps,b,,\n", "same unit and signal as row 1"),
    ("UH-1,fan_amps,,analog-thing,\n", "is not an object ID"),
    ("UH-1,,a,,\n", "no signal"),
])
def test_bad_rows_are_reported_with_their_row(tmp_path, rows, message):
    path = tmp_path / "p.csv"
    path.write_text(HEADER + rows)
    with pytest.raises(PointsFileError, match=message):
        PointsFile.load(path)


def test_comment_rows_and_the_export_header_are_skipped(tmp_path):
    path = tmp_path / "p.csv"
    bas_points.write_file(path, [{"unit": "UH-1", "signal": "fan_amps", "object_name": "x"}])
    path.write_text(path.read_text() + "# a note,,,,\n")
    pf = PointsFile.load(path)
    assert list(pf.rows) == [("UH-1", "fan_amps")]


def test_export_keeps_edited_names_adds_new_points_and_drops_stale_rows(tmp_path):
    shutil.copytree("configs", tmp_path / "configs")
    host_yaml = tmp_path / "configs" / "station-1.yaml"
    (tmp_path / "configs" / "bas_points.csv").unlink()
    out = tmp_path / "configs" / "bas_points.csv"
    out.write_text(HEADER + "AHU-1,ma_temp,MA-T,,mine\nUH-1,space_temp,,\"analog-value,9\",\nGONE-1,x,y,,\n")
    summary = export_bas_points(str(host_yaml), str(out))
    assert "294 points (2 kept, 292 added" in summary and "dropped" in summary and "GONE-1 x" in summary
    pf = PointsFile.load(out)
    assert len(pf.rows) == 294
    assert pf.rows[("AHU-1", "ma_temp")]["object_name"] == "MA-T"
    assert pf.rows[("AHU-1", "ma_temp")]["description"] == "mine"
    assert pf.rows[("UH-1", "space_temp")]["object"] == "analog-value,9"
    assert pf.rows[("AHU-1", "sa_temp")]["object_name"] == "sa_temp"        # new: base name
    assert pf.rows[("AHU-1", "sa_temp")]["description"]                     # from the signal
    assert ("GONE-1", "x") not in pf.rows
    # the exported file runs the host with no warnings about missing rows
    async def go():
        cfg = load_host_config(str(host_yaml))
        host = Host(cfg, demo=True, demo_controllers=False)
        try:
            assert all(p.in_points_file for u in host.units for l in u.all_links() for p in l.points)
        finally:
            host.close()
    run(go())


def test_demo_controllers_answer_to_base_names(tmp_path):
    """The demo logic asks for base names (ma_temp); the mock holds the file's name (ma_temp_1)."""
    async def go():
        cfg = load_host_config("configs/station-1.yaml")
        cfg["instances"] = [i for i in cfg["instances"] if i["name"] in ("WX-1", "UH-1")]
        host = Host(cfg, demo=True)
        try:
            mock = next(m for m in host.mocks if m.device_instance == 240104)
            assert "fan_amps_1" in mock.app.objectName and "fan_amps" not in mock.app.objectName
            assert mock.value("fan_amps") == mock.value("fan_amps_1")
        finally:
            host.close()
    run(go())
