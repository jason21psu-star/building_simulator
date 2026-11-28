# Air handlers built from sections, with outdoor air from a DOAS: design

Status: **built** (user doc: [DOAS.md](DOAS.md)). This is step 3 of the modularization
plan:
1. Drive interface: built ([DRIVE_INTERFACE_DESIGN.md](DRIVE_INTERFACE_DESIGN.md)).
2. Vendor interfaces for chillers, boilers and generators: built
   ([EQUIPMENT_INTERFACE_DESIGN.md](EQUIPMENT_INTERFACE_DESIGN.md)).
3. **AHU built from sections, with a general connection system (including
   outdoor air from a DOAS): this document.**

**As built.** All twelve questions in section 11 were built with their proposed
defaults. Changes and details found while building:
- **Every golden trace is unchanged**, including the new `ahu_full` and
  `air_coupled`; AHU-1's schematic is unchanged (screenshot compared).
- **Supply fans have backdraft dampers** *(A)*: with no supply fan pressure
  there is no supply flow, so a DOAS exhaust fan can't pull outdoor air
  backwards through a stopped supply fan.
- **DOAS-1's building leakage** is 8,000 cfm at 1 in. w.c. *(A)* in its own
  space; on station 1 it uses AHU-1's building (`space_of`).
- **Preheat added after the build**: DOAS-1 frosted and tripped at −5 °F
  without one, so a HW preheat coil (fails open, `ph_vlv` AO-6, `ph_lat` AI-18)
  now sits between the OA filter and the wheel: 37 points (see
  [DOAS.md](DOAS.md)).
- **New config keys:** `add_commands`, `add_monitor` and `controller.add_writes`
  append to a template's lists, so AHU-1 gets its three DOAS points without
  repeating its template.
- The DOAS demo starts the supply fan 20 s (real time) after the dampers prove,
  not 60 s, so it shows up promptly at high host speeds.
- AHU-1's demo opens its DOAS damper when the unit has one.

As in steps 1 and 2, today's AHU moves onto the new structure first **with
its behaviour unchanged**, protected by golden traces. New equipment (the
DOAS) then reuses the same sections.

No manuals were provided for a DOAS. Its sizes, sequence-relevant hardware
and timings are assumptions, marked *(A)*. Questions for review are in
section 11, each with a proposed default.

## 1. What changes for a trainee

| | Today | After step 3 |
|---|---|---|
| AHU-1 | One fixed model (`ahu_vav_econ`), 43 points | **The same unit and the same 43 points**, described as a list of sections in its template |
| A different AHU | New Python model | A new section list in YAML: e.g. single supply fan, no return fan, no humidifier |
| Outdoor air | Always from the weather station, through the economizer OA damper | From outdoors, **or ducted from a DOAS** into the mixing plenum |
| DOAS | — | **New unit DOAS-1:** 100 % OA, energy wheel, cooling / dehumidifying coil, reheat, supply and exhaust fans |
| Plant connections | `chw_from` / `hw_from` per unit, with each plant knowing the AHU, VAV and unit heater models by name | Each **coil** is a water connection to a plant branch. Existing keys still work |
| Air connections | `served_by` (VAV boxes in an AHU's duct) | `served_by` plus **`oa_from`** (an inlet fed by another unit's supply duct) and a shared **space** (building pressure, exhaust) |

## 2. Sections

A section is one piece of the air path. It owns its hardware points, its
faults, its physics and its share of the pressure drop. A unit is an ordered
list of sections on a **supply path** and, optionally, a **return / exhaust
path**, joined at a mixing plenum or an energy wheel.

| Section type | Hardware it brings | Physics (reused from today's AHU) | Used by |
|---|---|---|---|
| `mixing_box` | OA / RA / EA dampers on one 2-10 V signal (or one signal each), fail positions | Opposed-blade dampers, the return-side solve (return plenum, mixing plenum, building pressure) | AHU-1 |
| `oa_intake` | OA damper, 2-position or 2-10 V, optional end switch | Damper conductance; draft through an open damper with the fans off | DOAS-1 |
| `ducted_inlet` | Isolation damper (2-position, end switch); entering air temp sensor | Flow driven by the source unit's duct pressure minus the mixing plenum pressure (section 6) | AHU-1 fed by DOAS-1 |
| `filter` | DP transmitter | Square-law loss with loading; blown filter | both |
| `water_coil` | 2-way valve (2-10 V), fail position, stroke time | `WaterCoil` (lumped node, dehumidification, freezing / burst coil); a **water connection** (section 5) | both |
| `steam_humidifier` | Enable BO, 2-10 V valve, hardwired high-limit humidistat | `SteamHumidifier`, wet duct | AHU-1 |
| `energy_wheel` | Wheel start / stop + speed (on a drive), rotation sensor | Sensible and latent effectiveness by speed, frost (section 7) | DOAS-1 |
| `fan_array` | N fans, each on its own drive, barometric dampers, CTs | Today's fan curves and parallel solve | AHU-1 supply |
| `fan` | One fan on a drive, CT | The same fan curve, scaled to its design flow | AHU-1 return, DOAS-1 supply / exhaust |
| `duct` | High static switch, static sensor at a position, smoke detector | Duct loss to the sensor; the terminals at the end (VAV boxes, aggregate VAV, a `ducted_inlet`, or a space) | both |
| `return` | RA smoke, CO2, RH, temperature | Return air from the space and the VAV zones | AHU-1 |
| `space` | — | Aggregate zones and building pressure (today's building model) | AHU-1, DOAS-1 direct mode |

**Sensors** are placed at **stations** between sections ("after `ph`"),
so a sensor reads the air where it is mounted. Today's `ma_temp` is a station
after the preheat coil, which is why it reads preheat leaving air. A sensor
can be averaging (the freezestat reads the coldest spot, with stratification)
or a point sensor.

**Safety chain:** a unit lists the devices wired in series into its drives'
safeties input, e.g. `[frz_stat, hi_static, ra_smoke, sa_smoke]`. This is
today's DI4 string, now data.

### Template format (proposed)

AHU-1's template becomes:

```yaml
equipment:
  type: ahu                     # sectioned air handler
  design_cfm: 24000
  supply:
    - { type: mixing_box, tag: ma, signal: ma_dmpr, oa_fail: closed, ra_fail: open, ea_fail: closed }
    - { type: filter, tag: pf, dp: pf_dp, clean_in: 0.35 }
    - { type: water_coil, tag: ph, medium: hw, valve: ph_vlv, fail: open, gpm: 26, ewt: 140, eat: 35, lat: 50 }
    - { type: station, sensors: [ { name: ma_temp, kind: averaging }, { name: frz_stat, kind: freezestat, setpoint: 38 } ] }
    - { type: fan_array, tag: sf, fans: 4, fan_cfm: 8000, drive: { model: ach580, wiring: hardwired } }
    - { type: water_coil, tag: clg, medium: chw, valve: clg_vlv, fail: closed, gpm: 180, ewt: 44, eat: 80, lat: 53 }
    - { type: water_coil, tag: htg, medium: hw, valve: htg_vlv, fail: closed, gpm: 26, cfm_share: 0.5, eat: 55, lat: 85 }
    - { type: steam_humidifier, tag: hum, enable: hum_enable, valve: hum_vlv, capacity: 250, high_limit: 75 }
    - { type: station, sensors: [ sa_rh, sa_temp, sa_smoke ] }
    - { type: duct, tag: sa, high_static: { name: hi_static, setpoint: 4.0 }, static_sensor: { name: sa_static, at: 0.75 }, terminals: vav }
  return:
    - { type: return, sensors: [ ra_smoke, ra_co2, ra_rh, ra_temp ] }
    - { type: fan, tag: rf, cfm: 22000, drive: { model: ach580, wiring: hardwired } }
  safety_chain: [ frz_stat, hi_static, ra_smoke, sa_smoke ]
  space: { people: 120, design_load: ... }
```

- The point names stay today's: each section names its points (`ma_dmpr`,
  `ph_vlv`, `sf1_ss` …). New sections without names get `<tag>_<role>`.
- The fault names stay today's (`ph_valve_stuck`, `sf2_bd_stuck_open`,
  `oa_actuator_failed` …): each section generates them from its tag.
- `ahu_vav_econ` stays a valid type: it is this section list, so existing
  host configs and saved scenarios keep working.
- **Instance overrides:** an instance can change a section's settings by tag
  (`sections: { ph: { gpm: 30 } }`) or add a section after a tag (`add:
  [{ after: ma, type: ducted_inlet, … }]`), without copying the template.

## 3. The air path solver

Today's AHU solves its airflow in two steps:
1. **Supply:** one bisection on duct static. The terminals' flow at that
   static sets the airflow, which sets the fan pressure needed; the fans'
   delivery at that pressure must match.
2. **Return:** one bisection on return flow, through the return fan, EA / RA
   / OA dampers and building leakage, giving the mixing plenum pressure,
   which feeds back (relaxed) into the next supply solve.

**Proposal:** keep this structure and generalize what goes into it, rather
than write a general network solver.
- The supply path's internal loss is the sum of each section's square-law
  coefficient (filter, coils, casing, wheel), as today's `k_filter + k_coils
  + k_duct`.
- The fans are whatever fan sections the path has.
- The terminals are whatever the duct ends in.
- The intake side is the `mixing_box` solve (today's), or, for a 100 % OA
  unit, the OA intake and filter losses against the outdoors.

This keeps AHU-1's numbers identical, so its golden trace holds, and it
covers the DOAS (one supply path, one exhaust path, coupled only through the
wheel's heat and moisture, not its pressure).

## 4. Air conditions through the unit

Each section transforms the air state `(t, w, CO2)` in path order, as the
AHU's step does today: mixing → preheat → fan heat → cooling coil →
heating coil → humidifier. A section only needs `step(h, air_in) ->
air_out`. Fan heat belongs to the fan section, so it lands where the fan is
(blow-through or draw-through falls out of the section order).

## 5. Connections (water, air, power)

### Water

Each `water_coil` section is a **water connection** with one interface the
plants use for every load:

| Plant reads | Plant writes |
|---|---|
| design gpm, flow gpm, leaving water temperature | supply temperature, branch differential pressure (% of design), plant available |

- The CHW and HW plants keep a list of connected coils per branch, in place of
  today's per-kind code (`m.cc`, `m.ph + m.hc`, `m.coil`, `m.hw_gpm`).
- VAV reheat coils and unit heater coils use the same interface, so the
  plants no longer know model types.
- **Config:** a unit's `chw_from` / `hw_from` / `*_branch` apply to all of
  its coils of that medium (today's behaviour). A coil can name its own:
  `{ type: water_coil, medium: hw, from: HWP-1, branch: WEST }`.

### Air

| Connection | Meaning | Config |
|---|---|---|
| Duct → terminals | VAV boxes in a unit's duct; their zones return to that unit | `served_by: AHU-1` (today) |
| Duct → inlet | A unit's supply duct feeds another unit's `ducted_inlet` | `oa_from: DOAS-1` on AHU-1 |
| Space | The building a unit serves: zone conditions and building pressure. Exhaust from other units draws from it | `space_of: AHU-1` on DOAS-1 |

### Power

Unchanged: `ats:` on an instance.

**All connections are resolved in one place** (`hvacsim/connections.py`),
not spread through the runner. It works without BACnet, so the golden traces
and tests can build a coupled set of units directly.

## 6. Coupling between units

Units step one after another in the host's order. A connection between two
units uses the other unit's value from the previous substep (0.25 s for the
air units), relaxed, as the AHU already does for its own mixing plenum
pressure.

**DOAS → AHU-1:**
- DOAS-1's duct ends in AHU-1's `ducted_inlet`. To the DOAS it looks like an
  orifice: the inlet damper's conductance, with AHU-1's mixing plenum
  pressure (last substep) behind it.
- AHU-1's `ducted_inlet` delivers the DOAS's air (its supply temperature,
  humidity ratio and CO2) at the flow the DOAS solved, into the mixing
  plenum, next to the economizer OA and the return air.
- With the inlet damper closed, the DOAS sees only its leakage. A DOAS
  running into a closed damper shows high duct static: a training case.

**DOAS exhaust and the space:** DOAS-1's exhaust draws from AHU-1's space.
That flow joins AHU-1's building pressure balance as an extra outflow, so
running the DOAS exhaust without its supply drives the building negative.

## 7. DOAS-1 *(A: no manual)*

**Unit:** 5,000 cfm, 100 % outdoor air, energy wheel, chilled water cooling
coil for dehumidification, hot water reheat, supply and exhaust fans on
hardwired drives.

```
OA ─[OA dmpr NC, ES]─ OA filter ─┬─ WHEEL (supply side) ─ CHW (NC) ─ HW reheat (NC) ─ SF ─ SAT/RH ─ SA SMK ─ duct ── AHU-1 mixing plenum (ducted inlet)
                                 │                                                                             or the space
EA ─[EA dmpr NC, ES]─ EF ────────┴─ WHEEL (exhaust side) ─ EA filter ──────────────────────────────────────── space (toilets / general exhaust)
```

The supply runs left to right; the exhaust runs right to left, from the
space through the wheel's exhaust side to the EA damper.

| Item | Value *(A)* |
|---|---|
| Supply / exhaust design | 5,000 / 4,500 cfm (AHU-1's 20 % minimum OA is 4,800 cfm) |
| Supply fan / exhaust fan | 1 × 7.5 HP / 1 × 5 HP, ACH580 hardwired (as the AHU fans) |
| Wheel | Enthalpy wheel, 0.75 sensible / 0.70 latent effectiveness at full speed and design airflow; 20 rpm on a small drive; effectiveness falls with speed and rises at lower face velocity |
| Frost | Exhaust leaving the wheel below its dew point and below 20 °F: frost builds, effectiveness drops and exhaust-side dP rises. Slowing or stopping the wheel defrosts |
| Cooling coil | 5,000 cfm, sized for 95 °F db / 75 °F wb outdoor air less what the wheel recovers, 52 °F leaving; 44 / 56 °F CHW |
| Reheat | HW, 52 → 70 °F at 140 °F water |
| Supply duct static | To AHU-1: 0.5-1.0 in. w.c. at the connection; to the space: a fixed outlet resistance |

**Points (proposed), DOAS-1's own controller:**

| Type | Points |
|---|---|
| AI | `oa_flow` (airflow station, cfm), `whl_lat` (wheel leaving air, supply side), `cc_lat` (cooling coil leaving), `sa_temp`, `sa_rh`, `sa_static`, `ea_temp` (exhaust entering the wheel), `ea_rh`, `ex_lat` (exhaust leaving the wheel, frost), `oaf_dp`, `eaf_dp`, `whl_dp` (exhaust side, frost), `sf_amps`, `sf_vfd_fb`, `ef_amps`, `ef_vfd_fb`, `whl_amps` |
| BI | `oa_dmpr_es`, `ea_dmpr_es` (end switches), `whl_rot` (rotation sensor), `frz_stat`, `sa_smoke`, `sf_vfd_flt`, `ef_vfd_flt`, `whl_vfd_flt` |
| AO | `clg_vlv`, `rh_vlv` (2-10 V), `sf_vfd_spd`, `ef_vfd_spd`, `whl_vfd_spd` (0-10 V) |
| BO | `oa_dmpr`, `ea_dmpr` (2-position), `sf_ss`, `ef_ss`, `whl_ss` |

That is 17 AI, 8 BI, 5 AO, 5 BO = 35 points. OA temperature and humidity come
from the weather station, as for AHU-1.

**Safeties *(A)*:** freezestat (after the wheel, manual reset) and supply
smoke detector in series into the SF and EF drives' safeties input. The
dampers' end switches are **not** in the chain: a fan that starts before its
damper proves open is the trainee's interlock to program.

**Faults:**
- **Wheel:** belt broken (rotation sensor open, no recovery), wheel stuck,
  frosting (forced), cross leakage (exhaust air carry-over raises supply CO2
  and humidity).
- **Dampers:** OA / EA actuator failed, end switch failed open / closed.
- **Filters:** loading, blown.
- **Coils:** today's coil faults (valve stuck, actuator failed, frozen coil).
- **Drives:** today's drive faults.
- **Sensors:** the usual offsets and failures.
- **Duct:** inlet damper on AHU-1 closed while the DOAS runs (high static,
  no OA to AHU-1).

**Web page:** the same generic renderer as AHU-1 (section 8), with the
wheel and both paths.

**Demo logic *(A)*:**
- Open dampers, prove the end switches, then start the fans; wheel on.
- Cooling coil to 52 °F leaving; reheat to 70 °F supply.
- Supply fan speed to the duct static setpoint (0.75 in.), exhaust fan at 90
  % of supply speed.
- Wheel slows when the exhaust leaving the wheel falls below 20 °F.

## 8. Web page

The AHU page today is a hand-drawn SVG for one layout. It becomes a renderer
that draws any section list: each section type has a drawing block, the
supply path runs left to right on top, and the return / exhaust path runs
underneath. AHU-1 must look as it does today; I'll check that with a
screenshot comparison. DOAS-1 gets its page from the same renderer.

## 9. Quality safeguards

**New golden traces, recorded before any refactor:**
- `ahu_full`: economizer swing, preheat and freeze event, cooling with
  dehumidification, heating, humidifier and its high limit, sensor faults.
  Today's `ahu` trace covers mostly the fans and pressures.
- `air_coupled`: AHU-1 with two simulated VAV boxes, fed by the CHW and HW
  plants (water connections), with a unit heater on the HW plant. This
  protects the connection refactor. It is built through today's runner
  linking.

**Must not change:** every existing trace (`ahu`, `chw_plant`, `hw_plant`,
the vendor and drive traces, `gen_plant`) and the two new ones, through
build steps 1-3.

**Tests:**
- **Section conformance tests** run against every section type: the points it
  declares exist, its faults are reachable, air passes through unchanged when
  it's inactive, and it gives no flow and no heat with no power.
- AHU-1's existing tests run unchanged against the sectioned AHU.
- **DOAS tests:** wheel effectiveness against speed, frost and defrost,
  dehumidification to the leaving setpoint, end switches, the safety chain,
  DOAS → AHU-1 airflow and mixed air, a closed inlet damper (high static), and
  exhaust without supply (negative building).
- Connection tests: per-coil branches, a missing plant (falls back to fixed
  parameters, with a warning), `oa_from` naming a unit with no supply duct
  (configuration error).

## 10. Build steps

1. **Record the new golden traces** on today's code.
2. **Sections framework:** section classes, the template format, the
   generalized solver; `ahu_vav_econ` becomes a section list. Every trace
   unchanged; the AHU tests unchanged.
3. **Connection system:** `connections.py`, the water connection interface,
   plants, VAV and unit heater moved onto it. Every trace unchanged.
4. **Page renderer** for sectioned units; AHU-1 screenshot compared.
5. **DOAS-1:** wheel, oa_intake and fan sections, template, page, tests,
   demo logic, docs.
6. **DOAS → AHU:** `ducted_inlet`, `oa_from`, the shared space; station 1
   (question 3); tests and docs.

Each step is committed on its own, with the full suite and the golden traces
passing.

## 11. Questions for review (proposed defaults)

1. **Build order.** *Default:* as in section 10. AHU-1 moves onto sections
   before anything new is added.
2. **Solver.** *Default:* keep today's two-step solve, generalized over the
   sections (section 3), rather than a general air network solver. That keeps
   AHU-1's numbers identical. A general solver can come later if a layout
   needs it (e.g. a relief fan and a return fan together).
3. **Station 1.** *Default:*
   - add **DOAS-1** (device 4010021, MAC 21, its own ALC controller);
   - give AHU-1 a **ducted inlet** from DOAS-1 (`oa_from: DOAS-1`) with an
     isolation damper (BO `doas_dmpr`, end switch BI `doas_dmpr_es`) and an
     entering air temperature (AI `doas_temp`);
   - **AHU-1 keeps its economizer.** Minimum OA can come from the DOAS, the
     economizer from the OA damper. AHU-1's 43 points stay; three are added.

   With the isolation damper closed and DOAS-1 off, AHU-1 behaves as today.
4. **DOAS-1 equipment.** *Default (A):* as in section 7: 5,000 cfm, enthalpy
   wheel on a drive, CHW coil, HW reheat, SF and EF on ACH580 hardwired
   drives, 2-position dampers with end switches, no preheat coil (frost by
   wheel speed).
5. **Where DOAS air goes.** *Default:* both modes. To an AHU's ducted inlet
   (`oa_from`), or, unconnected, straight to the space through a fixed
   outlet resistance. Station 1 uses the AHU mode.
6. **DOAS points.** *Default (A):* the 35 points in section 7, unprefixed
   names (it is its own device and controller, like AHU-1).
7. **Coupling between units.** *Default:* the previous substep's value,
   relaxed (section 6). A simultaneous solve of both units isn't needed at
   training-level dynamics.
8. **Exhaust and building pressure.** *Default:* one space per AHU; DOAS-1's
   exhaust draws from AHU-1's space (`space_of: AHU-1`).
9. **Config syntax.** *Default:* section lists in the template; instances
   override by tag or add sections; `chw_from` / `hw_from` / `served_by` /
   `ats` keep working as shorthands; new `oa_from` and per-coil `from` /
   `branch`.
10. **Web page.** *Default:* one renderer for every sectioned unit, replacing
    the hand-drawn AHU drawing, checked against today's screenshot.
11. **Section types in this step.** *Default:* only those AHU-1 and DOAS-1
    need (section 2). Electric heat, DX cooling, a single supply fan with
    inlet vanes, relief fans and plate heat exchangers can be added later as
    new section types.
12. **Wheel model.** *Default (A):* effectiveness by speed and face velocity,
    frost below 20 °F exhaust leaving temperature, as in section 7. If you
    have a wheel manufacturer's data (e.g. a selection report), I'll use its
    numbers instead.
