"""
Run a simulator host:  python -m hvacsim configs/station-1.yaml

One host = one IP address.  The host is a BACnet router to a virtual network
and every equipment instance in the config is its own BACnet device there.

Command-line overrides:
  --address 192.168.1.51/24     host IP address (BACnet/IP, port 47808 default)
  --controller UH-1=240115  point an instance at a different BAS controller
  --web-port 8081               web page port
  --speed 10                    run the physics 10x faster than real time
  --demo                        no network: in-process mock BAS controllers
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import bacnet_io, bas_points, connections, navigation
from .bas_points import PointsFile
from .config import load_host_config
from .models import MODELS

log = logging.getLogger("hvacsim")

DEMO_LAN = "demo-lan"
PLANT_TYPES = ("chw_plant", "hw_plant", "gen_plant")   # several BACnet devices on one model (plant_runner.PlantSim)


class UnitSim:
    """One equipment instance: physics model + its own BACnet device."""

    def __init__(self, inst: Dict[str, Any], host: "Host"):
        self.cfg = inst
        self.name = inst["name"]
        eq = inst["equipment"]
        model_cls = MODELS.get(eq["type"])
        if model_cls is None:
            raise SystemExit(f"{self.name}: unknown equipment type {eq['type']!r}; known: {list(MODELS)}")
        self.model = model_cls(eq.get("params") or {})
        self.app = bacnet_io.build_node(inst, host.vlan_name, host.virtual_network)
        self.commands, self.params = bacnet_io.add_command_points(self.app, self.model, inst.get("commands"))
        self.monitors = bacnet_io.add_monitor_points(self.app, self.model, inst.get("monitor"))
        self.link = bacnet_io.ControllerLink.from_config(
            self.app, self.model, inst.get("controller") or {}, host.directory, host.ip_network,
            unit=self.name, points_file=host.bas_points)
        self.started_at = time.monotonic()
        self.weather: Optional["UnitSim"] = None          # host weather station feeding this unit
        self.served_by: Optional["UnitSim"] = None        # AHU whose duct this unit sits in
        self.weather_params: Dict[str, str] = {}
        self.address = f"{host.virtual_network}:{inst['mac']}"
        self.events: deque = deque(maxlen=200)
        self._watch: Dict[str, Any] = {}
        self.step_error: Optional[Dict[str, Any]] = None   # set by Host.step while this unit's step fails

    def event(self, text: str) -> None:
        self.events.appendleft({"t": time.strftime("%H:%M:%S"), "sim": round(self.model.sim_time), "text": text})
        log.info("%s: %s", self.name, text)

    def all_links(self) -> List[bacnet_io.ControllerLink]:
        return [self.link]

    def close(self) -> None:
        self.app.close()

    def step(self, dt: float) -> None:
        if self.weather is not None:
            for param, signal in self.weather_params.items():
                self.model.p[param] = self.weather.model.signals[signal]
        if "device_offline" in self.model.faults or self.model.TYPE == "vfd_fan":
            # a drive's fieldbus adapter is powered by the drive: no power (ATS), no BACnet
            failed = "device_offline" in self.model.faults and self.model.faults["device_offline"].active
            self.app.offline = failed or (self.model.TYPE == "vfd_fan" and not self.model.power_ok)
        bacnet_io.read_commands(self.model, self.commands, self.params)
        if "efb_idle_s" in self.model.inputs:
            mode = self.model.p.get("comm_loss_mode", "any_message")
            last = bacnet_io.last_fieldbus_activity(self.app, self.commands, self.params, mode)
            self.model.set_input("efb_idle_s", time.monotonic() - (last or self.started_at))
        if dt > 0:
            self.model.step(dt)
        bacnet_io.update_monitors(self.model, self.monitors)
        self._log_changes()

    def _log_changes(self) -> None:
        m = self.model
        watched = {f"input {d.name}": m.inputs[d.name] for d in m.INPUTS if d.kind == "binary"}
        for d in m.SIGNALS:
            if d.kind == "binary" or (d.kind == "text" and d.name != "warnings"):
                watched[d.name] = m.signals[d.name]
        for k, v in watched.items():
            if k in self._watch and self._watch[k] != v:
                extra = ""
                if k.startswith("input "):
                    for cp in self.commands:
                        if cp.input == k[6:]:
                            pr = bacnet_io.priority_summary(cp.obj)["active_priority"]
                            extra = f" ({cp.name} @ priority {pr})" if pr else f" ({cp.name} relinquished)"
                shown = v if isinstance(v, str) else ("ON" if v else "OFF")
                self.event(f"{k} -> {shown}{extra}")
            self._watch[k] = v

    def summary(self) -> Dict[str, Any]:
        link = self.link.snapshot()
        return {
            "name": self.name,
            "equipment": self.model.TYPE,
            "device_instance": int(self.cfg["device_instance"]),
            "address": self.address,
            "controller": link["device_instance"],
            "writes_ok": all(p["ok"] for p in link["points"]) if link["points"] else None,
            "active_faults": sum(1 for f in self.model.faults.values() if f.active),
            "uses_weather": self.weather is not None,
            "stopped": self.step_error,
        }

    def state(self) -> Dict[str, Any]:
        m = self.model
        return {
            "unit": {**self.summary(), "description": m.DESCRIPTION, "sim_time": round(m.sim_time, 1)},
            "signals": m.signals,
            "inputs": m.inputs,
            "params": m.p,
            "param_info": [
                {"name": k, "id": i.id, "label": i.label, "group": i.group, "units": i.units,
                 "choices": i.choices, "minimum": i.minimum, "maximum": i.maximum, "value": v}
                for k, i, v in m.param_items()
            ],
            "conditions": m.CONDITIONS,
            "weather_driven": list(self.weather_params),
            "weather_source": self.weather.name if self.weather else None,
            "served_by": self.served_by.name if self.served_by else None,
            "actions": m.ACTIONS,
            "faults": [
                {"name": f.name, "label": f.label, "group": f.group, "kind": f.kind,
                 "units": f.units, "description": f.description,
                 "active": m.faults[f.name].active, "value": m.faults[f.name].value}
                for f in m.FAULTS
            ],
            "commands": [
                {"name": c.name, "object": bacnet_io.objid_text(c.objid), "input": c.input,
                 **bacnet_io.priority_summary(c.obj)}
                for c in self.commands
            ],
            "param_objects": [
                {"name": pp.name, "object": bacnet_io.objid_text(pp.objid), "param": pp.param,
                 "value": m.p[pp.param]}
                for pp in self.params
            ],
            "monitor": [
                {"name": p.name, "object": bacnet_io.objid_text(p.objid), "signal": p.signal,
                 "value": m.signals[p.signal]}
                for p in self.monitors
            ],
            "controller": self.link.snapshot(),
            "events": list(self.events)[:50],
        }


class Host:
    def __init__(self, cfg: Dict[str, Any], demo: bool = False, demo_controllers: bool = True):
        self.cfg = cfg
        self.demo = demo
        h = cfg["host"]
        self.name = h["name"]
        self.ip_network = int(h["ip_network"])
        self.virtual_network = int(h["virtual_network"])
        self.speed = float(h.get("speed", 1.0))
        self.step_s = float(h.get("step", 0.1))
        self.paused = False
        self.directory = bacnet_io.NameDirectory()
        # object names the simulator looks up in the BAS (docs/BAS_POINTS_DESIGN.md); None: base names
        self.bas_points = PointsFile.load(Path(h["bas_points"])) if h.get("bas_points") else None
        self.sim_time = 0.0
        self.utility_ok = True              # utility power (host wide; the plant's UPS keeps some loads)
        self.restore_at: Optional[float] = None

        self.vlan_name = f"vlan{self.virtual_network}"
        bacnet_io.make_virtual_network(self.vlan_name)
        if demo:
            bacnet_io.make_virtual_network(DEMO_LAN)
        self.router = bacnet_io.build_router(h, self.vlan_name, DEMO_LAN if demo else None)
        self.units: List[Any] = [self._make_unit(inst) for inst in cfg["instances"]]
        config_order = {u.name: i for i, u in enumerate(self.units)}
        self.weather = self._link_weather(h.get("weather"))
        connections.link_all(self.units, self.unit)     # water, air (docs/AHU_SECTIONS_DESIGN.md section 5)
        self.nav = navigation.Navigation(self.units, cfg.get("navigation"), config_order)   # page order, systems
        self.gen = self._link_gen()
        self.modbus = self._make_modbus()
        self.mocks: List[Any] = []
        try:
            self._check_bas_points()
        except Exception:
            self.close()
            raise
        self.mocks = self._build_demo_controllers() if (demo and demo_controllers) else []

    def _check_bas_points(self) -> None:
        """Rows naming no point stop the host; points with no row are reported once (design Q4, Q5)."""
        if self.bas_points is None:
            return
        absent = self.bas_points.check_unused(u.name for u in self.units)
        if absent:
            log.warning("%s: rows for unit(s) not on this host are skipped: %s",
                        self.bas_points.path.name, ", ".join(absent))
        missing = [f"{u.name} {p.signal}" for u in self.units for link in u.all_links()
                   for p in link.points if p.in_points_file is False]
        if missing:
            log.warning("%s: %d point(s) have no row and use their base name: %s%s", self.bas_points.path.name,
                        len(missing), ", ".join(missing[:20]), " ..." if len(missing) > 20 else "")

    def _make_unit(self, inst: Dict[str, Any]):
        if inst["equipment"].get("type") in PLANT_TYPES:
            from .plant_runner import PlantSim
            return PlantSim(inst, self)
        return UnitSim(inst, self)

    def _link_gen(self):
        """Instances with `ats: ATS-n` get their power from that ATS of the generator plant."""
        gens = [u for u in self.units if u.model.TYPE == "gen_plant"]
        if len(gens) > 1:
            raise SystemExit("only one gen_plant per host is supported")
        gen = gens[0] if gens else None
        for u in self.units:
            tag = u.cfg.get("ats")
            if not tag:
                continue
            if gen is None:
                log.warning("%s: ats %r but no generator plant on this host - powered by the host-wide utility", u.name, tag)
                continue
            a = gen.model.ats_by_tag(tag)
            if a is None:
                raise SystemExit(f"{u.name}: ats {tag!r} is not in {gen.name} ({[x['tag'] for x in gen.model.ats]})")
            gen.model.loads.append({"model": u.model, "ats": a, "name": u.name})
            u.ats = a
        return gen

    MODBUS_PORT = {"gen_plant": 502, "chw_plant": 5021, "hw_plant": 5022}

    def _make_modbus(self):
        """One Modbus TCP server per plant with Modbus equipment (the generator plant, or any
        plant with a Modbus vendor in its CSV); plant.modbus.port picks its port."""
        from .modbus_tcp import ModbusTcpServer
        self.modbus_servers = []
        for u in self.units:
            fn = getattr(u.model, "modbus_units", None)
            units = fn() if fn else {}
            if not units:
                continue
            mb = (u.cfg.get("plant") or {}).get("modbus") or {}
            bind = "127.0.0.1" if self.demo else str(mb.get("bind") or str(self.cfg["host"]["address"]).split("/")[0])
            port = int(mb.get("port", self.MODBUS_PORT.get(u.model.TYPE, 502)))
            u.modbus = ModbusTcpServer(units, bind, port, name=u.name)
            self.modbus_servers.append(u.modbus)
        return self.gen.modbus if self.gen is not None else None

    def power(self, ok: bool, minutes: Optional[float] = None) -> None:
        """Utility power fail / restore for the whole host (optional automatic restore)."""
        self.utility_ok = bool(ok)
        self.restore_at = self.sim_time + minutes * 60.0 if (not ok and minutes) else None
        for u in self.units:
            if getattr(u, "ats", None) is not None:
                continue                      # powered through its ATS (the generator plant decides)
            if hasattr(u.model, "set_utility"):
                u.model.set_utility(self.utility_ok)
                u.event("UTILITY POWER " + ("RESTORED" if ok else "FAILED")
                        + (f" (restores in {minutes:g} min)" if (not ok and minutes) else ""))

    def unit(self, name: Optional[str]) -> UnitSim:
        if not name:
            return self.units[0]
        for u in self.units:
            if u.name == name:
                return u
        raise KeyError(f"no unit named {name!r}")

    def _link_weather(self, name: Optional[str]) -> Optional[UnitSim]:
        """Share one weather station's true outdoor conditions with every unit that uses them."""
        stations = [u for u in self.units if u.model.TYPE == "weather_station"]
        if name:
            stations = [u for u in stations if u.name == name]
            if not stations:
                raise SystemExit(f"host.weather: no weather_station instance named {name!r}")
        if not stations:
            return None
        wx = stations[0]
        for u in self.units:
            if u is not wx and u.model.WEATHER_PARAMS and u.cfg.get("use_weather", True):
                u.weather = wx
                u.weather_params = dict(u.model.WEATHER_PARAMS)
        # the station steps first so everyone sees this step's weather
        self.units.remove(wx)
        self.units.insert(0, wx)
        return wx

    def _build_demo_controllers(self):
        from .mockbas import AhuDemoLogic, DoasDemoLogic, MockController, Thermostat, VavDemoLogic

        mocks: Dict[int, MockController] = {}

        def mock_for(dev: int) -> MockController:
            if dev not in mocks:
                port = bacnet_io.virtual_port(1, DEMO_LAN, self.ip_network, 0x10 + len(mocks))
                mocks[dev] = MockController(dev, port, name=f"BAS-DEMO-{dev}")
            return mocks[dev]

        for unit in self.units:
            if unit.model.TYPE in PLANT_TYPES:
                from .mockbas import GenPlantDemoLogic, HwPlantDemoLogic, PlantDemoLogic
                for link in unit.all_links():
                    mock = mock_for(link.device_instance)
                    for pt in link.points:
                        mock.add_point(pt.object_name or f"{unit.name}_{pt.signal}",
                                       bacnet_io.objid_text(pt.fixed_objid) or pt.demo_object,
                                       unit.model.signal_def(pt.signal).units, alias=pt.base_name)
                if (unit.cfg.get("plant") or {}).get("demo_logic", True) and unit.links:
                    first = mock_for(next(iter(unit.links)))
                    cls = {"hw_plant": HwPlantDemoLogic, "gen_plant": GenPlantDemoLogic}.get(unit.model.TYPE, PlantDemoLogic)
                    first.logics.append(cls(first, unit, mocks))
                continue
            demo_cfg = unit.cfg.get("demo") or {}
            if not unit.link.points and not demo_cfg.get("writes") and not demo_cfg.get("logic"):
                continue   # nothing for a demo controller to do (e.g. the weather station)
            dev = unit.link.device_instance or 240000 + int(unit.cfg["mac"])
            mock = mock_for(dev)
            zone_name = None
            for pt in unit.link.points:
                name = pt.object_name or f"{unit.name}_{pt.signal}"
                objid = bacnet_io.objid_text(pt.fixed_objid) or pt.demo_object
                units = unit.model.signal_def(pt.signal).units
                mock.add_point(name, objid, units, alias=pt.base_name)
                if pt.signal == "space_temp":
                    zone_name = name
            if demo_cfg.get("logic") == "ahu":
                mock.logics.append(AhuDemoLogic(mock, int(unit.cfg["device_instance"]), label=unit.name))
            elif demo_cfg.get("logic") == "doas":
                mock.logics.append(DoasDemoLogic(mock, int(unit.cfg["device_instance"]), label=unit.name))
            elif demo_cfg.get("logic") == "vav":
                mock.logics.append(VavDemoLogic(mock, int(unit.cfg["device_instance"]),
                                                float(unit.model.p["box_max_cfm"]), label=unit.name))
            for w in demo_cfg.get("writes", []) or []:
                mock.add_network_output(int(unit.cfg["device_instance"]), w["object"], w["value"],
                                        int(w.get("priority", 10)), label=unit.name, every=int(w.get("every", 10)))
            valve = next((c for c in unit.commands if c.input == "valve_cmd"), None)
            if zone_name and valve:
                mock.add_thermostat(Thermostat(
                    label=unit.name.lower().replace("-", "_"), zone_object=zone_name,
                    target_device=int(unit.cfg["device_instance"]),
                    target_object=bacnet_io.objid_text(valve.objid)))
        return list(mocks.values())

    async def announce(self) -> None:
        try:
            await self.router.nse.i_am_router_to_network()
        except Exception as err:  # pragma: no cover - informational only
            log.warning("router announcement failed: %s", err)

    async def run(self) -> None:
        await asyncio.sleep(0.2)
        await self.announce()
        for server in self.modbus_servers:
            await server.start()
        tasks = [asyncio.create_task(link.run()) for u in self.units for link in u.all_links()]
        tasks += [asyncio.create_task(m.run()) for m in self.mocks]
        last = time.monotonic()
        try:
            while True:
                await asyncio.sleep(self.step_s)
                now = time.monotonic()
                dt = 0.0 if self.paused else (now - last) * self.speed
                last = now
                self.step(dt)
        finally:
            for t in tasks:
                t.cancel()

    def step(self, dt: float) -> None:
        self.sim_time += dt
        if self.restore_at is not None and self.sim_time >= self.restore_at:
            self.power(True)
        for u in self.units:
            try:
                u.step(dt)
            except Exception as err:             # a failing unit is stopped and shown; the rest of the host keeps running
                text = f"{type(err).__name__}: {err}"
                if u.step_error is None or u.step_error["error"] != text:
                    log.exception("%s: simulation step failed (same error not logged again)", u.name)
                    u.event(f"SIMULATION STOPPED: {text}")
                    u.step_error = {"error": text, "since": round(self.sim_time, 1)}
            else:
                if u.step_error is not None:
                    u.event("simulation running again")
                    u.step_error = None

    def close(self) -> None:
        for server in getattr(self, "modbus_servers", []):
            server.close()
        for u in self.units:
            u.close()
        for m in self.mocks:
            m.app.close()
        self.router.close()
        bacnet_io.release_virtual_network(self.vlan_name)
        if self.demo:
            bacnet_io.release_virtual_network(DEMO_LAN)

    def overview(self) -> Dict[str, Any]:
        """Every unit's status and key values in one response (docs/NAVIGATION_DESIGN.md section 4)."""
        units = []
        for n in self.nav.order:
            u = self.unit(n)
            m = u.model
            spec = getattr(u, "_key_spec", None)
            if spec is None:
                spec = u._key_spec = navigation.key_spec(m, u.cfg)
            units.append({**u.summary(), **self.nav.info(n), "description": m.DESCRIPTION,
                          "key": navigation.key_values(m, spec),
                          "faults": [f.label for f in m.FAULTS if m.faults[f.name].active],
                          "link_problems": _link_problems(u)})
        h = self.host_state()
        h.pop("units"), h.pop("demo_controllers")
        return {"host": {**h, "sim_time": round(self.sim_time, 1)}, "units": units}

    def host_state(self) -> Dict[str, Any]:
        h = self.cfg["host"]
        return {
            "name": self.name,
            "device_instance": int(h["device_instance"]),
            "address": "in-process demo network" if self.demo else h["address"],
            "ip_network": self.ip_network,
            "virtual_network": self.virtual_network,
            "speed": self.speed,
            "paused": self.paused,
            "demo": self.demo,
            "weather": self.weather.name if self.weather else None,
            "utility_ok": self.utility_ok,
            "restore_in": round(self.restore_at - self.sim_time) if self.restore_at is not None else None,
            "units": [{**self.unit(n).summary(), **self.nav.info(n)} for n in self.nav.order],
            "systems": self.nav.systems,
            "demo_controllers": [m.snapshot() for m in self.mocks],
        }


def _link_problems(u) -> List[str]:
    """Controller link trouble for the overview: failing writes, per controller."""
    links = [u.link] if hasattr(u, "link") else list(getattr(u, "links", {}).values())
    out = []
    for link in links:
        snap = link.snapshot()
        pts = snap["points"]
        bad = [p for p in pts if p["ok"] is False]
        if bad:
            out.append(f"controller {snap['device_instance']}: {len(bad)} of {len(pts)} writes failing")
    return out


def apply_overrides(cfg: Dict[str, Any], args: argparse.Namespace) -> Dict[str, Any]:
    h = cfg["host"]
    if args.address:
        h["address"] = args.address
    if args.speed is not None:
        h["speed"] = args.speed
    if args.web_port is not None:
        cfg.setdefault("web", {})["port"] = args.web_port
    for item in args.controller or []:
        name, _, dev = item.partition("=")
        matches = [i for i in cfg["instances"] if i["name"] == name and "plant" not in i]
        if not matches or not dev.isdigit():
            raise SystemExit(f"--controller expects NAME=DEVICE_ID with a known instance name, got {item!r}")
        matches[0]["controller"]["device_instance"] = int(dev)
    return cfg


async def amain(args: argparse.Namespace) -> None:
    from .web import start_web

    cfg = apply_overrides(load_host_config(args.config), args)
    host = Host(cfg, demo=args.demo)
    web_cfg = cfg.get("web", {}) or {}
    port = int(web_cfg.get("port", 8080))
    await start_web(host, web_cfg.get("host", "0.0.0.0"), port)
    log.info("%s: router device %s on %s, IP network %s -> virtual network %s; %d instance(s); web :%d",
             host.name, cfg["host"]["device_instance"],
             "demo network" if args.demo else cfg["host"]["address"],
             host.ip_network, host.virtual_network, len(host.units), port)
    for u in host.units:
        if hasattr(u, "facets"):
            u.event(f"started as devices {u.summary()['device_instance']}; writing to controllers "
                    + ", ".join(str(c) for c in u.links))
        else:
            u.event(f"started as device {u.cfg['device_instance']} at {u.address}; "
                    f"writing to controller {u.link.device_instance}")
    try:
        await host.run()
    finally:
        host.close()


def export_bas_points(config: str, out: str) -> str:
    """Write the BAS points file for a host: every point, existing names kept."""
    cfg = load_host_config(config, require_points_file=False)
    cfg["host"].pop("bas_points", None)          # base names; the existing file is merged in by export()

    async def run() -> str:
        host = Host(cfg, demo=True, demo_controllers=False)
        try:
            return bas_points.export(host, Path(out))
        finally:
            host.close()
    return asyncio.run(run())


def main() -> None:
    ap = argparse.ArgumentParser(description="HVAC equipment training simulator host")
    ap.add_argument("config", help="host YAML file")
    ap.add_argument("--address", help="host BACnet/IP address, e.g. 192.168.1.51/24")
    ap.add_argument("--controller", action="append", metavar="NAME=ID",
                    help="BAS controller device ID for an instance (repeatable)")
    ap.add_argument("--web-port", type=int)
    ap.add_argument("--speed", type=float, help="time acceleration factor")
    ap.add_argument("--demo", action="store_true",
                    help="no network: run mock BAS controllers on an in-process network")
    ap.add_argument("--export-bas-points", metavar="CSV",
                    help="write every point the simulator writes into the BAS to this CSV, keeping the "
                         "names already in it, then exit (docs/BAS_POINTS_DESIGN.md)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.export_bas_points:
        logging.basicConfig(level=logging.ERROR)
        print(export_bas_points(args.config, args.export_bas_points))
        return
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
