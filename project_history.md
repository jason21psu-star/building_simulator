# Project history: HVAC equipment simulators for ALC training

A summary of what was built, the key decisions and why, and what is still
open. Written on 2026-12-01 to hand the project over to a new account. The
repository and its `docs/` folder are the source of truth; this file points
into them.

- **Code:** `hvacsim/` (Python 3, bacpypes3, aiohttp), 55 commits on `main`
  from 2026-11-21 to 2026-11-29.
- **Tests:** `python -m pytest -q`, 326 passing at handover (about 3 minutes).
- **Run it:** `python -m hvacsim configs/station-1.yaml` (lab network), or add
  `--demo --speed 20` to run with no network or controllers. Web page on
  port 8080.

---

## 1. What it is

Software stand-ins for real building equipment, so ALC (Automated Logic)
trainees can program, commission and troubleshoot against equipment that
behaves like the real thing: physics, sequences, safeties, vendor point
lists and fault codes, and instructor-injected faults. One simulator host
(one PC, one IP address) presents a whole training station on the BACnet
network.

---

## 2. What was built

### Platform

| Piece | Where | What it does |
|---|---|---|
| BACnet virtual router | `bacnet_io.py`, `runner.py` | One IP and one UDP port per host. The host is a BACnet router to a virtual network; every simulated device is its own BACnet device on it. |
| Two integration modes | `bacnet_io.py` | **Mode A, virtual I/O:** the ALC controller's network outputs write the simulator's objects (the "field wiring"), and the simulator writes sensor values into the ALC controller's out-of-service inputs, found by object name. **Mode B:** the ALC reads and writes the equipment's own object list (chillers, boilers, drives on fieldbus, weather station). |
| Modbus TCP | `modbus_tcp.py` | Gensets and any Modbus vendor (Trane, Crest, AERCO and Cat variants) on a per-plant Modbus server; Cat EMCP on its own native port. |
| Config | `config.py`, `configs/` | Host YAML plus templates with `{placeholders}`, CSV equipment schedules (VAVs, plant equipment), and `add_commands` / `add_monitor` / `controller.add_writes` to extend a template for one instance. Change orders are YAML edits (`docs/CHANGE_ORDERS.md`). |
| Connections | `connections.py` | Links between units: water (`chw_from` / `hw_from` and branch), air (`served_by`, `oa_from`, `space_of`), power (`ats`). Also sets the step order. |
| Web page | `web.py`, `static/` | Overview landing page, system tabs with sub-tabs, a breadcrumb, an equipment drawing per type, fault injection, priority arrays, controller-link status, event log, keypads and displays. |
| Demo mode | `mockalc.py` | In-process mock ALC controllers with simple stand-in sequences, so everything runs with no network. `tools/mock_alc.py` is a fake controller for a real network. |
| Golden traces | `tests/golden/` | Recorded behaviour that every refactor must reproduce (relative tolerance 1e-6). |

### Equipment (station 1: `configs/station-1.yaml`)

The host is 192.168.70.5/24 (192.168.0.79 at handover), IP network 2400, virtual network 5001, router
device 4010000.

| Unit(s) | Type | Highlights | User doc |
|---|---|---|---|
| UH-1, UH-2 | `hw_unit_heater` | 2-position valve, aquastat fan interlock, CT | README |
| WX-1 | `weather_station` | Shared OA temperature / RH for the ALC and every simulator | README |
| SF-1..4-VFD | `vfd_fan` | Bench drives: ABB ACH580 and Yaskawa Z1000, hardwired and BACnet, keypads, parameters, fault codes | `VFD_ACH580.md`, `VFD_Z1000.md` |
| AHU-1 | `ahu_vav_econ` | Economizer, 4-fan array with barometric dampers, return fan, 5 drives, preheat / CHW / HW coils, steam humidifier, safety chain. Built from sections. 46 points on station 1. | `AHU_DESIGN.md` |
| DOAS-1 | `doas` | 100 % OA, HW preheat, enthalpy wheel with frost, CHW, reheat, SF / EF. Feeds AHU-1's mixing plenum. 37 points. | `DOAS.md` |
| VAV-1..6 | `vav_rh` | Reheat boxes in AHU-1's duct, zones with loads, CSV schedule | `VAV_DESIGN.md` |
| CHP-1 | `chw_plant` | CH-1/2 YORK YK (OptiView), CH-3 Trane CenTraVac (Symbio 800), towers, TES decoupler, headered pumps, risers | `CHILLER_PLANT_DESIGN.md`, `CHILLER_TRANE_CVHE.md` |
| HWP-1 | `hw_plant` | B-1/2 Lochinvar Crest, B-3 AERCO Benchmark 4000 (Edge), primary / secondary, decoupler, branches | `HW_PLANT_DESIGN.md`, `BOILER_CREST.md`, `BOILER_AERCO_BMK.md` |
| GEN-PLANT-1 | `gen_plant` | 4 × 1,000 kW gensets paralleled N+1 (Cummins PC 3.3; Caterpillar EMCP 4.4 via `generators_cat.csv`), paralleling master, 4 ATSs, load shedding. Powers every unit through its ATS. | `GENERATOR_DESIGN.md`, `GENSET_CAT_EMCP4.md` |

### Build order (short)

1. **Nov 21–24:** unit heater, the BACnet virtual router, ACH580 drive, weather
   station, AHU-1, VAV boxes.
2. **Nov 26–27:** chilled water plant, hot water plant and generator plant,
   each designed in a reviewed doc first.
3. **Nov 27–28, modularization:**
   - Step 1: drive interface, adding the Yaskawa Z1000.
   - Step 2: chiller, boiler and genset vendor interfaces, adding Trane CVHE,
     the Crest rebuilt from its manuals, AERCO Benchmark and Cat EMCP 4.4.
   - Step 3: air units built from sections plus the connection system, adding
     DOAS-1.
4. **Nov 28–29, usability and fixes:**
   - DOAS-1 preheat coil;
   - web navigation (overview, system tabs, `configs/navigation.yaml`);
   - plant I/O device model name as a setting;
   - clearer boiler BMS display;
   - fix for Reset equipment on the plants.

---

## 3. Key decisions and why

### How the work was run

- **Design doc first, then build.** Every major piece started as
  `docs/*_DESIGN.md` with numbered review questions, each with a proposed
  default. The owner answered them; the build started on "no comments, begin
  build". *Why:* decisions are made once, on paper, and the docs stay as the
  record. Each design doc ends with as-built notes.
- **Manuals first; assumptions marked *(A)*.** Vendor behaviour (point lists,
  codes, sequences, timings) comes from the manufacturers' manuals, cited in
  each doc. Anything not in a manual is marked *(A)*. *Why:* trainees must be
  able to trust that what they see matches the real product, and the
  instructor can see what is a guess.
- **Golden traces before every refactor.** Behaviour was recorded before each
  restructure, and the refactor had to reproduce it exactly. *Why:* the
  modularization moved a lot of code without changing what trainees see.
- **Commit directly to `main`**, with tests passing at every commit.

### Architecture

- **One host = one IP = a BACnet router to a virtual network.** *Why:* a lab
  PC can present dozens of devices without dozens of IPs. Several BACnet
  programs on one Linux machine don't reliably share port 47808, so there is
  one process per host.
- **Device numbering `40SSUUU`** (station, unit), virtual network 5000 +
  station. *Why:* keeps simulators out of the ALC device range and makes
  stations predictable.
- **Mode A virtual I/O for field devices.** The simulator writes into the ALC
  controller by object name, not instance. *Why:* trainees name points in
  their own program; looking them up by name follows the trainee's design.
- **Mode B for "smart" equipment** (chillers, boilers, drives on fieldbus,
  gensets on Modbus). *Why:* integrating vendor BACnet / Modbus points is a
  core skill, so each vendor's real object list and codes are served.
- **Vendor interfaces** (drives, chillers, boilers, gensets). Plants use roles
  ("enable", "rate_cmd", "supply_t") and each vendor maps them to its own
  points. *Why:* add or swap a vendor (the `model` column in the plant CSV)
  without touching the plants.
- **Air units built from sections, with one page renderer.** *Why:* AHU
  variants and the DOAS reuse the same parts. A new unit is a section list in
  YAML, not new code.
- **Connections resolved in one place** (`connections.py`). *Why:* water, air
  and power links between units were scattered; one place gives one step
  order and one set of error messages.
- **The generator plant powers everything through ATSs** (`ats:` per
  instance). A utility failure cascades: UPS loads, ATS transfer, gensets,
  load shedding, retransfer after 30 min (closed transition). *Why:* power
  events are a key training scenario for plant sequences.

### Equipment and page decisions (examples)

- **AHU-1 keeps its economizer when fed by DOAS-1.** Minimum OA comes from the
  DOAS, free cooling from the OA damper.
- **DOAS-1:**
  - supply fan backdraft dampers *(A)*;
  - preheat coil added after the build showed frost trips at −5 °F;
  - end switches deliberately left out of the safety chain (an interlock
    trainees must program).
- **Crest boiler:** honours the manual's AV0 Configuration bits. The BAS
  enable / rate are ignored unless AV0 = 5, and the 120 s BAS timer counts
  real seconds. The page's BMS line says which source the boiler is using and
  why.
- **Navigation:** every air handler (DOAS included) is its own tab; VAVs sit
  under their AHU; unit heaters and bench drives share a tab each. The order
  lives in `configs/navigation.yaml`. Every unit page links back to the
  overview.
- **Settings in config, not code**, where an instructor might want to change
  them: plant I/O model names (`plant.io_model_name`), navigation order,
  overview values (`overview:`), unit model names (`model_name:`).

---

## 4. What is still open

### To verify on the lab system

- **The Reset equipment fix** (commit `5dae180`): a GEN-PLANT-1 reset during
  an outage left every load on a stale ATS with no power once the gensets
  stopped. Reproduced and fixed here, with tests. It still needs a check on
  the lab PC after updating to the latest `main`.
- **Nothing has been tested against real equipment or a finished ALC
  program.** Every vendor model is built from its manual; each user doc says
  so. The first real sequences written by trainees will be the real test.

### Known limitations (owner decided to leave as is)

- **Tests depend on station 1's unit names.** Renaming a unit in
  `station-1.yaml` (e.g. CHP-1 → "CHW System") works in the simulator, but
  about 10 tests and one golden trace look those names up. The fix would be a
  separate test config.
- **Phone width:** unit pages scroll sideways on a phone. The owner is not
  concerned.

### Suggested next steps (not started)

- **More equipment** is planned (owner, 2026-12-01).

- **Tidy the station-1 header comment:** it still says "B-1..3 Lochinvar
  Crest", but B-3 is an AERCO.

### Not modelled (by design or for later; details in each doc)

- **AHU / DOAS:** wheel purge sector, plate heat exchangers, DX or electric
  heat sections, DOAS air straight into zones, one DOAS feeding several AHUs.
- **AERCO Edge:** BST cascade, O2 trim, Combination and Outdoor Reset modes,
  DHW, analog remote signals, slow shutdown.
- **Cat EMCP 4.4:** speed / voltage biasing, utility monitoring, fuel
  transfer, legacy log, Level 3 passwords.
- **Drives:** Z1000 PI controllers and sequence timers; parameter access by
  number over BACnet.
- **Generator plant:** paralleling switchgear vendor (the master is a generic
  DMC-1500-style register map).

### Since the handover (2026-12-01, new account)

- Fixed `test_hw_plant_over_bacnet_demo`: it assumed B-1 leads, but the demo
  rotates the lead boiler by ISO week, so it failed two weeks in three.
- Station 1 moved to 192.168.70.5/24.
- **ALC point names end in `_1`**: every object the simulator looks up in an
  ALC controller (`ma_temp_1`, `b1_alarm_1`; UH-2 now uses `fan_amps_1`).
  Simulator objects and vendor lists keep their names. See README.
- A stopped unit shows a red banner on its page and on the overview.
- Trainees have started writing ALC programs against the simulator.
- Work is committed to a branch for the owner's review, then merged to `main`.

### Vendor neutral (2026-12-04, `docs/BAS_POINTS_DESIGN.md`)

- **"ALC" became "BAS"** in the code, web page, configs and docs, so the
  simulator assumes no controls vendor. This history keeps "ALC" where it
  describes what happened.
  - `mockalc.py` was renamed `mockbas.py`;
  - `tools/mock_alc.py` was renamed `tools/mock_bas.py`.
- **BAS point names are set in `configs/bas_points.csv`** (one row per
  point), replacing the built-in `_1` rule above.
  - Station 1's file keeps the `_1` names.
  - Refresh it after adding equipment with `--export-bas-points`.
- **Unit heaters renamed** `UH-1`, `UH-2` (were `UH-1-SIM`, `UH-2-SIM`).
  These are also their BACnet device names.

### HW loop pressures (2026-12-05, `docs/HW_LOOP_PRESSURE_DESIGN.md`)

- Reported: HWP-1's loop pressure moved only with temperature. That is right
  for the expansion tank, but nothing else in the plant read a pressure.
- `hw_loop_press` stays at the tank (secondary pump suction). New sensors:
  - `hw_suct_press` and `hw_dis_press` on the secondary controller;
  - `hw_remote_press` at each branch end.

  The discharge and branch-end pressures follow pump speed and valve position.
- Optional `elevation_ft` column in `hw_branches.csv`.
- Each new sensor has a failed fault (reads 0).
- `configs/bas_points.csv` now has 298 rows.
- Branch flow already rises as the HW supply falls (valves open); no change.

---

## 5. Moving to the new account

1. **Move the repository.** Transfer it on GitHub, or push a full clone
   (`git clone --mirror`, then `git push --mirror` to the new remote). Both
   keep the full history; the commit messages and design docs are the
   decision record.
2. **On the lab PC:**
   ```bash
   pip install -r requirements.txt
   python -m hvacsim configs/station-1.yaml
   ```
   Then point a browser at port 8080 on the lab PC.
3. **Read first:**
   - `README.md`: the equipment table, config files and code layout;
   - `docs/CHANGE_ORDERS.md`: how to change points, names and tabs;
   - the design docs, for why things are the way they are.
4. **To continue the same way:**
   - write a design doc with review questions and defaults;
   - get the answers, then build;
   - mark assumptions *(A)*;
   - record golden traces before any refactor;
   - keep `python -m pytest -q` green on `main`.
