"""'Reset equipment' on the page (EquipmentModel.restart): what other units link to survives a reset."""

import asyncio

from hvacsim.config import load_host_config
from hvacsim.runner import Host


def test_gen_plant_reset_during_an_outage_keeps_the_loads_on_their_ats():
    asyncio.run(_gen())


async def _gen():
    host = Host(load_host_config("configs/station-1.yaml"), demo=True, demo_controllers=False)
    try:
        g, hw = host.unit("GEN-PLANT-1").model, host.unit("HWP-1").model
        for _ in range(60):
            host.step(1.0)
        host.power(False)
        for _ in range(120):
            host.step(1.0)
        clock0 = g.clock0
        g.restart()                                           # the page's Reset equipment
        assert g.clock0 == clock0                             # the plant clock doesn't jump ahead
        assert all(x["ats"] is next(a for a in g.ats if a["tag"] == x["ats"]["tag"]) for x in g.loads)
        for _ in range(60):
            host.step(1.0)
        host.power(True)
        t = host.sim_time
        while host.sim_time < t + 32 * 60:                    # past the 30 min retransfer: gensets stop
            host.step(2.0)
        assert [a["pos"] for a in g.ats] == ["N"] * 4 and g.bus_f == 0.0
        assert hw.power_ok and hw.utility_ok                  # was: frozen on the old ATS record, NO POWER
        assert all(host.unit(n).model.power_ok for n in ("AHU-1", "CHP-1", "VAV-1", "UH-1-SIM"))
    finally:
        host.close()


def test_plant_reset_keeps_its_branches_linked_to_the_coils():
    asyncio.run(_plants())


async def _plants():
    host = Host(load_host_config("configs/station-1.yaml"), demo=True, demo_controllers=False)
    try:
        for name in ("HWP-1", "CHP-1"):
            m = host.unit(name).model
            loads = m.loads if name == "HWP-1" else m.water_loads
            m.restart()
            ids = {id(b) for b in m.branches}
            assert loads and all(id(x["branch"]) in ids for x in loads), name
        host.step(5.0)
        hw = host.unit("HWP-1").model
        ahu = host.unit("AHU-1").model
        assert ahu.coils[0].conn.supply_t == hw.signals["shws_actual"] or abs(
            ahu.coils[0].conn.supply_t - hw.signals["shws_actual"]) < 0.5
    finally:
        host.close()
