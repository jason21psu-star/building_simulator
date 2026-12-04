# DOAS-1 and air units built from sections

DOAS-1 is a dedicated outdoor air unit built from the same sections as AHU-1
(`hvacsim/models/air_unit.py`, `hvacsim/models/components/sections.py`). The
design is in [AHU_SECTIONS_DESIGN.md](AHU_SECTIONS_DESIGN.md).

No DOAS manual was provided, so its sizes, timings and wheel numbers are
assumptions, marked *(A)*.

## DOAS-1 on station 1

| Item | Value |
|---|---|
| Device | 4010021, MAC 21 (5001:21), template `templates/doas.yaml`, type `doas` |
| BAS controller | 240108 (trainee design) |
| Water | cooling coil on CHP-1 East riser, preheat and reheat coils on HWP-1 East branch |
| Power | ATS-4 |
| Supply | **into AHU-1's mixing plenum** (`oa_from: DOAS-1` on AHU-1) |
| Exhaust | **from AHU-1's building** (`space_of: AHU-1` on DOAS-1) |

```
OA ─[OA dmpr NC, ES]─ OA filter ─ HW preheat (NO) ─ PH LAT ─┬─ WHEEL ─ WHL LAT / FZ ─ CHW (NC) ─ CC LAT ─ HW reheat (NC) ─ SF ─ SAT / RH / SMK ─ duct ── AHU-1 mixing plenum
EA ─[EA dmpr NC, ES]─ EF ────────────────────────────────────┴─ WHEEL ─ EA filter ──────────────────────────────────────────────────── AHU-1's building
```

**Equipment *(A)*:**
- 5,000 cfm supply, 4,500 cfm exhaust (AHU-1's 20 % minimum OA is 4,800 cfm).
- Enthalpy wheel: 0.75 sensible / 0.70 latent effectiveness at full speed and
  design airflow, 20 rpm on a small drive. Effectiveness falls with speed (1 −
  e^−4N) and rises at lower face velocity.
- HW preheat −10 → 20 °F at design (16 gpm, 140 °F), fails **open** (spring
  return), signal wire monitored like AHU-1's preheat.
- Cooling coil to 52 °F leaving (55 gpm, 44 °F water); HW reheat 52 → 70 °F
  (10 gpm, 140 °F).
- SF 7.5 HP, EF 5 HP and the wheel motor on ACH580 drives, hardwired like the
  AHU fans.

## Points (37)

| Type | Points |
|---|---|
| AI (18) | `oa_flow` (airflow station), `ph_lat` (preheat leaving, entering the wheel), `whl_lat`, `cc_lat`, `sa_temp`, `sa_rh`, `sa_static`, `ea_temp`, `ea_rh`, `ex_lat` (exhaust leaving the wheel), `oaf_dp`, `eaf_dp`, `whl_dp` (wheel exhaust side), `sf_amps`, `sf_vfd_fb`, `ef_amps`, `ef_vfd_fb`, `whl_amps` |
| BI (8) | `oa_dmpr_es`, `ea_dmpr_es` (closed = proven open), `whl_rot` (closed = turning), `frz_stat`, `sa_smoke`, `sf_vfd_flt`, `ef_vfd_flt`, `whl_vfd_flt` |
| AO (6) | `ph_vlv` (2-10 V, fails open), `clg_vlv`, `rh_vlv` (2-10 V), `sf_vfd_spd`, `ef_vfd_spd`, `whl_vfd_spd` (0-10 V) |
| BO (5) | `oa_dmpr`, `ea_dmpr` (2-position, spring closed), `sf_ss`, `ef_ss`, `whl_ss` |

The AIs and BIs are written into the BAS controller; the names above are
base names, and the BAS names are set in `configs/bas_points.csv` (station 1:
`oa_flow_1`, `frz_stat_1`, …). The AOs and BOs are the simulator's terminals
and keep the names above.

**On AHU-1 for DOAS-1** (station 1, added to its template's points with
`add_commands` / `controller.add_writes`):
- BO-7 `doas_dmpr`: the DOAS air isolation damper, 2-position, spring closed.
- BI `doas_dmpr_es`: its end switch.
- AI `doas_temp`: DOAS air entering the mixing plenum.

AHU-1 now has 46 hardware points.

## What trainees meet

**Safety chain:** the freezestat (after the wheel, manual reset) and the SA
smoke detector are in series into the SF and EF drives' safeties input.
- The **end switches are not in the chain**. A fan started before its damper
  proves open is the trainee's interlock to program.
- The **wheel drive is not in the chain**: it keeps turning after a trip.

**Start-up:** open both dampers and prove them. Start the wheel and the
exhaust fan, then the supply fan.
- Starting everything at once in cold weather sends unrecovered outdoor air
  past the freezestat while the wheel and exhaust fan are still ramping, and it
  trips.
- With the fans off, an open OA damper lets cold air drift in (as on AHU-1).
- The supply fan has a backdraft damper *(A)*: the exhaust fan can't pull
  outdoor air backwards through it.

**Frost:**
- Frost builds when the exhaust leaves the wheel saturated below 20 °F (about
  0 °F outdoors with a humid building).
- Effectiveness then falls and the exhaust-side dP (`whl_dp`) rises.
- Slowing or stopping the wheel defrosts it, at the cost of recovery.
- The **preheat coil** before the wheel is the frost control: holding about
  10 °F entering the wheel keeps the exhaust leaving it above 20 °F with a
  72 °F building (at −5 °F outdoors that is about 35 % valve, 65 MBH).
  Slowing the wheel also defrosts it, but costs recovery: use it as a backup.
- With the preheat valve **closed** in deep cold, the stagnant water in the
  coil freezes in about 8 minutes (`phc_frozen`), and at −10 °F the wheel
  frosts and the freezestat trips within 10 minutes. The coil fails open on
  loss of power, but a broken signal wire reads 0 V and closes it.

**Pressure:**
- DOAS-1's exhaust is part of AHU-1's building balance.
- Exhaust without supply drives the building negative. Supply without
  exhaust pressurizes it and relieves out through any open EA path.

**Into AHU-1:**
- With AHU-1's DOAS damper closed, DOAS-1 deadheads (duct static over 1.5 in.).
- With it open, the DOAS air pressurizes AHU-1's mixing plenum. AHU-1's
  economizer OA damper, if it isn't fully closed, then lets some of that air
  out rather than in (`oa_cfm` negative).
- AHU-1 keeps its economizer: minimum OA comes from DOAS-1, free cooling from
  the OA damper.

**Faults (beyond the usual dampers, filters, coils, drives and sensors):**
- wheel belt broken: motor runs, wheel stops, rotation sensor open;
- wheel seized: motor stalls;
- forced frosting;
- cross leakage: exhaust carry-over raises supply CO2 and humidity;
- rotation sensor failed;
- end switch failed open / closed.

**Demo logic *(A)*:**
- Prove the dampers, start the wheel and EF, then the SF 20 s (real time)
  later.
- SF on OA airflow (4,500 cfm), EF at 90 % of SF speed.
- HW preheat −10 → 20 °F at design (16 gpm, 140 °F), fails **open** (spring
  return), signal wire monitored like AHU-1's preheat.
- Preheat to 10 °F entering the wheel (fans on or off), cooling coil to
  52 °F leaving, reheat to 70 °F.
- Slow the wheel as a backup when `ex_lat` still falls below 20 °F.
- AHU-1's demo opens its DOAS damper.

## Air units built from sections

Each unit is a section list: AHU-1 is the preset `ahu_vav_econ`, DOAS-1 the
preset `doas` (both in `air_unit.py`).

| Section | What it is |
|---|---|
| `mixing_box` | OA / RA / EA dampers on one signal, the return-side airflow solve |
| `damper` | 2-position (BO) or modulating damper, optional end switch; supply or exhaust path |
| `ducted_inlet` | air from another unit's duct into the mixing plenum, isolation damper, end switch, temperature |
| `filter` | DP transmitter, loading, blown filter |
| `water_coil` | 2-way valve, fail position, freezing; a water connection |
| `steam_humidifier` | enable, valve, high-limit humidistat |
| `energy_wheel` | wheel drive, effectiveness, frost, rotation sensor |
| `fan_array` / `fan` | fans on hardwired drives (barometric dampers for the array) |
| `station` | sensors between sections (temperature, RH, smoke, freezestat) |
| `duct` | static sensor, high static switch, the terminals: VAV boxes, or a fixed outlet (space / ducted inlet), airflow station |
| `return` / `exhaust_air` | return or exhaust air sensors |
| `space` | aggregate zones, occupancy, building pressure |

**Changing a unit for one instance** (host config):

```yaml
    equipment:
      params:
        unit:
          sections: { ph: { gpm: 30 } }                    # change a section by tag
          add: [ { after: ma, type: ducted_inlet, tag: doas, signal: doas_dmpr,
                   end_switch: doas_dmpr_es, temp: doas_temp } ]
    add_commands: [ ... ]            # appended to the template's commands
    add_monitor: [ ... ]
    controller:
      add_writes: [ ... ]            # appended to the template's controller writes
```

A different unit is equipment type `ahu` with `params: { unit: { supply:
[...], return: [...], safety_chain: [...] } }`, or `{ preset: ..., ... }`.

**Connections** (`hvacsim/connections.py`):

| Key | On | Meaning |
|---|---|---|
| `chw_from` / `hw_from`, `chw_branch` / `hw_branch` | any unit | every coil of that medium on that plant branch |
| `from` / `branch` in a `water_coil` section | a coil | this coil's own plant / branch |
| `served_by` | a VAV box | sits in that unit's duct |
| `oa_from` | an air handler with a `ducted_inlet` | that unit's supply duct feeds the inlet |
| `space_of` | a DOAS | its exhaust draws from that unit's building |
| `ats` | any unit | power from that ATS |

## Page

Both units use one renderer (`static/views/air_unit.js`). The supply path is
drawn left to right; the return path (AHU-1) or the exhaust path (DOAS-1, the
wheel spanning both) is drawn above it. Screenshots:
[ahu-page.png](ahu-page.png), [doas-page.png](doas-page.png).

## Not modelled

Wheel purge sector, plate heat exchangers, DX or
electric heat sections, DOAS air straight into zones (it goes to an AHU or to
one aggregate space), sharing one DOAS between several AHUs. Nothing has been
tested against a real DOAS or BAS program.
