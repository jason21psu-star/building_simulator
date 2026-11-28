# Simulator page navigation: order, systems and an overview: design

Status: **design for review**. Questions are in section 6, each with a
proposed default. Nothing here changes a model, a BACnet object or a golden
trace: this is the web page and the `/api` data behind it.

Station 1 now has 18 instances, and the page shows one tab per instance. This
design covers three changes that work together:

1. **Display order** (option 1): tabs sorted by kind of equipment, not by the
   order the simulator steps the units.
2. **Systems with sub-tabs** (option 3): the top row shows systems, and
   picking one shows its units in a second row.
3. **Overview page** (option 5): the first tab is a grid of every system and
   unit with status, faults and a few key values.

## 1. Today

- `nav#tabs` in `static/index.html` draws one button per entry of
  `host.units`. That list comes from `/api/state` every second.
- `host.units` is in **step order**: `connections.order()` sorts `Host.units`
  by `RANK` so that the weather station, the generator plant and the DOAS step
  first. So the tabs read WX-1, GEN-PLANT-1, DOAS-1, AHU-1, UH-1-SIM, UH-2-SIM,
  SF-1..4-VFD, VAV-1..6, CHP-1, HWP-1. Neither the config's order nor any
  grouping shows.
- Each tab has a status dot from `summary()`:
  - **red**: one or more active faults (`active_faults`);
  - **green**: every controller write is OK (`writes_ok` true);
  - **amber**: a controller write is failing (`writes_ok` false);
  - **grey**: the unit writes nothing to a controller.
- The selected unit is in the URL (`#VAV-3`), so a link opens that unit.
- The plants are already one tab each: chillers, boilers, pumps and
  generators are drawn inside the plant's page.

**What links units today** (from `connections.py` and the config):

| Link | On | Meaning | Station 1 |
|---|---|---|---|
| `served_by` | a VAV box | in that unit's duct | VAV-1..6 → AHU-1 |
| `oa_from` | an air handler | that unit's supply feeds this unit's ducted inlet | AHU-1 ← DOAS-1 |
| `space_of` | a DOAS | exhausts from that unit's building | DOAS-1 → AHU-1 |
| `chw_from` / `hw_from` | any unit with coils | water from that plant | AHU-1, DOAS-1, VAVs, UH-1 → HWP-1 / CHP-1 |
| `ats` | any unit | power from that ATS | almost everything → GEN-PLANT-1 |

**Correction to the earlier options note:** SF-1..4-VFD are **not** AHU-1's
fan drives. AHU-1's four supply fan drives and its return fan drive are
modelled inside AHU-1. SF-1..4-VFD are standalone bench drives, each with its
own fan, used for drive training: ACH580 and Z1000, hardwired and on BACnet.
They have no link to AHU-1, and this design does not invent one.

## 2. Display order (option 1)

The tabs, and the units within each system, use a **display order** that is
separate from the step order. `Host.units` keeps the step order the physics
needs. `host_state()` sends the units in display order, each with its
`category`, `system` and `rank`.

**Categories** follow the equipment type, in this order:

| # | Category | Types | Station 1 |
|---|---|---|---|
| 1 | Site | `weather_station`, `gen_plant` | WX-1, GEN-PLANT-1 |
| 2 | Plants | `chw_plant`, `hw_plant` | CHP-1, HWP-1 |
| 3 | Air | `ahu_vav_econ`, `ahu`, `doas` | AHU-1, DOAS-1 |
| 4 | Zones | `vav_rh` | VAV-1..6 |
| 5 | Heating | `hw_unit_heater` | UH-1-SIM, UH-2-SIM |
| 6 | Drives | `vfd_fan` | SF-1..4-VFD |

- Within a category, units keep **config file order**. That is the order the
  instructor wrote them in, and the order the CSV schedules list them.
- A type the table doesn't know goes last, in config order.
- An instance can set `category: <name>` to move to another category, for
  example a lab unit heater shown with the air units.

Without option 3, this alone gives:
`WX-1 GEN-PLANT-1 │ CHP-1 HWP-1 │ AHU-1 DOAS-1 │ VAV-1 … VAV-6 │ UH-1 UH-2 │ SF-1 … SF-4`,
with a thin divider between categories. Option 3 builds on this order.

## 3. Systems and sub-tabs (option 3)

### 3.1 What a system is

Every unit belongs to exactly one **system**, the group it is shown in.

1. **Air:** an air handler is a system. Its children are:
   - the units with `served_by` naming it (VAV boxes);
   - the units it takes air from with `oa_from` (DOAS-1).
2. **Plants, weather, generators:** each is its own system with no children.
   Water and power links do **not** make parents: AHU-1 is on HWP-1's water,
   but it stays its own system, and everything is on GEN-PLANT-1's power.
3. **Standalone units of one category** become one shared system named after
   the category, such as "Unit heaters" or "Drives". This only happens when
   there are two or more of them. UH-1 is on HWP-1's water but has no air
   parent, so it goes with UH-2 in "Unit heaters".
4. **Override:** an instance can set `system: <name>`. It names a unit
   (becoming that unit's child) or a shared system name (created if new). For
   example, `system: AHU-1` on the four bench drives would show them under
   AHU-1 for a lab where they stand next to it.

A unit fed by two parents (a DOAS feeding two AHUs, not possible today) goes
under the first. `oa_from` already allows only one.

**Station 1:**

```
Overview │ WX-1 │ GEN-PLANT-1 │ CHP-1 │ HWP-1 │ AHU-1 (8) │ Unit heaters (2) │ Drives (4)
```

When AHU-1 is selected:

```
AHU-1 · DOAS-1 │ VAV-1 · VAV-2 · VAV-3 · VAV-4 · VAV-5 · VAV-6
```

The parent comes first, then its children in display order (category, then
config). Categories are separated by the same divider as in section 2.

### 3.2 Behaviour

- **System tab status dot:** the worst status of the system's units (red,
  then amber, then green, then grey). A count badge shows how many units have
  active faults, for example "AHU-1 (8) ●2".
- **One-unit systems** (WX-1, CHP-1 and so on) show no second row; clicking
  the system tab opens the unit directly.
- **Remembers the last unit:** going back to AHU-1 reopens the child you were
  on (kept per browser in `localStorage`; the page still works without it).
- **URLs stay the same:** `#VAV-3` opens AHU-1's row with VAV-3 selected, so
  existing links and bookmarks keep working.
- **Links from the drawings:** where a page already draws another unit,
  clicking it opens that unit:
  - the DOAS inlet on AHU-1's drawing;
  - "from AHU-1" on DOAS-1's drawing;
  - the connected-unit names in the HW plant's branch table;
  - the "VAV boxes" rows on AHU-1's page (open the first box).
- **Small screens:** both rows wrap as the tabs do today.

### 3.3 Data

`summary()` gains `category`, `system` and `parent` (the parent unit's name, or
null). `host_state()` adds a `systems` list:

```json
{"name": "AHU-1", "units": ["AHU-1", "DOAS-1", "VAV-1", "...", "VAV-6"], "head": "AHU-1"}
{"name": "Unit heaters", "units": ["UH-1-SIM", "UH-2-SIM"], "head": null}
```

`head` is the unit the system is named after; it is null for a shared system.
The page builds both rows from this list, so the rules in 3.1 live in one
place: a new `hvacsim/navigation.py`, next to `connections.py`, and they are
tested there.

## 4. Overview page (option 5)

The first top tab, **Overview**, is a grid with one card per system, in
display order.

```
┌ AHU-1 ───────────────────────── ● ┐ ┌ CHP-1 ─────────────────────── ● ┐
│ SAT 55.2 °F · static 1.48" ·      │ │ CHWS 44.1 °F · 212 tons · dP     │
│ 18,400 cfm · occupied             │ │ 12.0 psi · 2 chillers            │
│ ─────────────────────────────────  │ └──────────────────────────────────┘
│ ● DOAS-1   SAT 70.1 · 4,480 cfm    │ ┌ GEN-PLANT-1 ────────────────── ● ┐
│ ● VAV-1    72.4 °F · 640 cfm       │ │ utility OK · 0 sets · 410 kW     │
│ ● VAV-2    73.0 °F · 480 cfm   ⚠1  │ └──────────────────────────────────┘
│ ...                               │
└───────────────────────────────────┘
```

- **Card header:** the system name, its worst status dot, the head unit's key
  values (or none for a shared system), and its fault count.
- **One row per unit:** dot, name, two or three key values, a fault badge,
  and the controller link state when it isn't OK ("controller 240107 not
  found", "3 writes failing").
- Clicking the header or a row opens that unit.
- **Host strip** at the top: sim time and speed, utility or generator power,
  any power restore countdown, and the total of active faults with a **Clear
  all faults** button (the host already has `/api/faults/clear` per unit; this
  calls it for each). This is the instructor's "what did I break" view.

**Key values per type** *(proposed)*. These are a class attribute `KEY` on each
model: a list of (signal, label, format).

| Type | Key values |
|---|---|
| `ahu_vav_econ` / `ahu` | `sa_temp`, `sa_static`, `supply_cfm`, `occupied` |
| `doas` | `sa_temp`, `supply_cfm`, `whl_rpm`, `ph_lat` |
| `vav_rh` | `zone_temp_actual`, `airflow_actual`, `reheat_mbh` |
| `chw_plant` | `schws_actual`, `building_tons`, `plant_dp` |
| `hw_plant` | `shws_actual`, `building_mbh`, `plant_dp` |
| `gen_plant` | `utility_ok`, `sets_online`, `site_kw` |
| `weather_station` | `oa_temp_actual`, `oa_rh_actual` |
| `hw_unit_heater` | `space_temp_actual`, `fan_running`, `heat_output` |
| `vfd_fan` | `output_freq`, `motor_current`, `running` / `fault_code` |

An instance or template can replace its list with `overview: [{signal, label}]`.

**Data:** a new `/api/overview` returns every unit's summary and key values
in one response, about 2 KB for station 1. While the Overview tab is open it
is polled once a second instead of `/api/state`. Opening a unit goes back to
`/api/state`.

## 5. Build plan

1. **`hvacsim/navigation.py`:** categories, display order, systems (the 3.1
   rules) and `category` / `system` config keys, with unit tests: station 1,
   overrides, unknown types, the one-unit and shared-system cases.
2. **Runner and web:** `summary()` fields, `host_state()["systems"]`, `KEY` on
   each model, `/api/overview`. Tests for the API.
3. **Page:** two-row navigation, remembered child, hash links, drawing links.
4. **Overview view:** cards, host strip, Clear all faults.
5. **Docs:** README page section, CHANGE_ORDERS (`category`, `system`,
   `overview` keys), screenshots; a Playwright check that every tab and card
   opens its unit with no console errors.

No model, BACnet or golden trace change, so the existing suite is the
regression check, plus the new tests.

## 6. Questions for review

1. **Category order.** *Default:* Site, Plants, Air, Zones, Heating, Drives
   (section 2). The alternative is plain config file order, with the
   instructor ordering the file.
2. **Weather and generators.** *Default:* WX-1 and GEN-PLANT-1 are separate
   top tabs. The alternative is one "Site" system holding both, which saves a
   top tab.
3. **DOAS-1 placement.** *Default:* under AHU-1 (it feeds AHU-1 by
   `oa_from`). The alternative keeps it as its own system, since it has its
   own controller and its own plant connections.
4. **Shared systems.** *Default:* two or more standalone units of one
   category become one system ("Unit heaters", "Drives"); a single one stays
   its own top tab.
5. **Bench drives.** *Default:* SF-1..4-VFD stay in "Drives", not under AHU-1
   (section 1). Station 1 can move them with `system: AHU-1` if that matches
   the lab.
6. **Overview as the landing page.** *Default:* the page opens on Overview
   when the URL names no unit; a `#unit` link still opens that unit.
7. **Key values.** *Default:* the table in section 4, set in each model's
   `KEY` with a per-instance `overview:` override.
8. **Clear all faults on the overview.** *Default:* yes, with a confirm
   dialog, since it clears every unit's faults at once.
9. **Hidden units.** *Default:* none hidden. The alternative is `hidden: true`
   on an instance, for units a class shouldn't see yet (they still run and
   talk BACnet).
10. **System tab badge.** *Default:* unit count in brackets plus a red fault
    count when any. The alternative is the status dot only.
