"""HW plant gauge pressures around the secondary loop (docs/HW_LOOP_PRESSURE_DESIGN.md)."""

import pytest

from hvacsim.models.components.hydronic import FT_PER_PSI
from tests.test_hw_plant import plant, run, start


def pressures(m):
    s = m.signals
    return {k: s[k] for k in ("loop_press", "suct_press", "dis_press", "east.press", "west.press")}


def test_pumps_off_every_pressure_is_the_tank_pressure():
    m = plant()
    run(m, 60)
    p = pressures(m)
    assert p["suct_press"] == p["dis_press"] == p["loop_press"]
    assert p["east.press"] == pytest.approx(p["loop_press"], abs=0.01)
    assert p["west.press"] == pytest.approx(p["loop_press"], abs=0.01)


def test_discharge_is_suction_plus_pump_head_and_the_branch_end_is_between():
    m = plant()
    start(m)
    run(m, 600)
    p = pressures(m)
    assert p["suct_press"] == p["loop_press"]                       # the tank is on the pump suction
    assert p["dis_press"] - p["suct_press"] == pytest.approx(m.h_sec / FT_PER_PSI, abs=0.01)
    assert p["dis_press"] - p["suct_press"] > 10.0
    for b in ("east.press", "west.press"):
        assert p["suct_press"] < p[b] < p["dis_press"]
    # the branch end sits half the remote DP above the mid-point of the loop's friction
    s = m.signals
    assert s["east.press"] - s["east.dp"] > p["suct_press"] - 0.01  # return side still above the tank


def test_faster_secondary_pump_raises_discharge_and_branch_end():
    m = plant()
    start(m, sec_speed=50.0)
    run(m, 600)
    slow = pressures(m)
    m.inputs["shwp1_vfd_spd"] = 100.0
    run(m, 120)
    fast = pressures(m)
    assert fast["dis_press"] > slow["dis_press"] + 5.0
    assert fast["east.press"] > slow["east.press"] + 2.0
    assert fast["suct_press"] == pytest.approx(slow["suct_press"], abs=0.2)   # only temperature moves the tank


def test_closing_load_valves_raises_discharge_and_branch_end():
    m = plant()
    m.load_fraction = lambda now: 0.9
    start(m, sec_speed=90.0)
    run(m, 900)
    open_ = pressures(m), m.signals["east.valve"], m.signals["secondary_flow"]
    m.load_fraction = lambda now: 0.15
    run(m, 600)
    closed = pressures(m), m.signals["east.valve"], m.signals["secondary_flow"]
    assert closed[1] < open_[1] and closed[2] < open_[2]              # the valves closed, flow fell
    assert closed[0]["dis_press"] > open_[0]["dis_press"]             # the pump rides up its curve
    assert closed[0]["east.press"] > open_[0]["east.press"]           # and the mains lose less


def test_temperature_moves_every_pressure_together():
    m = plant()
    m.load_fraction = lambda now: 0.1                                 # light load, two boilers at full fire
    start(m, boilers=(1, 2), rate=100.0)
    run(m, 300)
    cold = pressures(m), m.signals["shws_actual"]
    run(m, 2400)
    warm = pressures(m), m.signals["shws_actual"]
    assert warm[1] > cold[1] + 10.0                                   # the loop warmed up
    cold, warm = cold[0], warm[0]
    assert warm["loop_press"] > cold["loop_press"] + 0.2
    assert warm["suct_press"] == warm["loop_press"]
    assert warm["dis_press"] - warm["suct_press"] == pytest.approx(m.h_sec / FT_PER_PSI, abs=0.01)


def test_waterlogged_tank_swings_every_pressure():
    m = plant()
    start(m)
    run(m, 600)
    ok = pressures(m)
    m.set_fault("exp_tank_waterlogged", True)
    run(m, 10)
    bad = pressures(m)
    rise = bad["loop_press"] - ok["loop_press"]
    assert rise > 1.0
    for k in ("suct_press", "dis_press", "east.press"):
        assert bad[k] - ok[k] == pytest.approx(rise, abs=0.3)


def test_elevation_lowers_only_the_branch_end_reading():
    low, high = plant(), plant()
    high.branches[0]["elevation_ft"] = 10 * FT_PER_PSI                 # 10 psi of static head
    for m in (low, high):
        start(m)
        run(m, 600)
    assert high.signals["dis_press"] == pytest.approx(low.signals["dis_press"], abs=1e-6)
    assert low.signals["east.press"] - high.signals["east.press"] == pytest.approx(10.0, abs=0.01)
    assert high.signals["west.press"] == pytest.approx(low.signals["west.press"], abs=1e-6)


def test_sensors_follow_the_truth_and_failed_ones_read_zero():
    m = plant()
    start(m)
    run(m, 600)
    s = m.signals
    assert s["hw_suct_press"] == pytest.approx(s["suct_press"], abs=0.3)
    assert s["hw_dis_press"] == pytest.approx(s["dis_press"], abs=0.3)
    assert s["east_hw_remote_press"] == pytest.approx(s["east.press"], abs=0.3)
    for f in ("hw_suct_press_failed", "hw_dis_press_failed", "east_hw_remote_press_failed"):
        m.set_fault(f, True)
    run(m, 5)
    assert s["hw_suct_press"] == s["hw_dis_press"] == s["east_hw_remote_press"] == 0.0
    assert s["west_hw_remote_press"] > 5.0


def test_new_sensors_go_to_the_secondary_and_branch_controllers():
    m = plant()
    io = m.io
    assert ("hw_suct_press", "hw_suct_press") in io[242002]["writes"]
    assert ("hw_dis_press", "hw_dis_press") in io[242002]["writes"]
    assert io[242012]["writes"][-1] == ("west_hw_remote_press", "hw_remote_press")
