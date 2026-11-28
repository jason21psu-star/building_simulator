# Simulator page navigation: order, systems and an overview: design

Status: **built** (user notes: README "Quick start", CHANGE_ORDERS "Web page
tabs"; screenshot [overview-page.png](overview-page.png)). The answers to the
section 6 questions are recorded there and folded into sections 2-4.

**As built.** Changes and details found while building:
- **Shared systems are opt-in per category** with `group: <name>` in the
  navigation file. Site and Plants have no group, so WX-1 / GEN-PLANT-1 and
  CHP-1 / HWP-1 stay separate tabs (question 2). Air has no group, so two AHUs
  without boxes never share a tab (question 3). Zones, Heating and Drives
  have groups ("Zones", "Unit heaters", "Drives").
- **No per-instance `category:` key:** a category's `units` list moves or
  pins a unit, so the order lives in one file.
- **Status dots keep today's colours:** amber for active faults, red for
  failing controller writes, green OK, grey no controller. A system shows its
  worst unit (faults first).
- **Clear all faults** is one endpoint, `POST /api/faults/clear_all`, not a
  call per unit.
- **`/api/overview`** is about 9.5 KB for station 1 (not 2 KB): each unit's
  summary, key values, active fault labels and link problems.
- **Air links in the navigation data** (`links`: `inlet_from`,
  `supply_to`, `exhaust_from`; `children`) let the drawings link to other
  units without the models knowing host names. DOAS-1's drawing now shows
  "from AHU-1" and "to AHU-1" (it was clipped "from space"), and the 100 %
  OA drawing got 55 px more width for them; AHU-1's drawing is unchanged.
- **Bench drive key values** list both drive families' signal names (ACH580
  `motor_current`, Z1000 `output_current`); a missing signal is skipped.
- **Back / forward** in the browser move between units and the overview.
- **Known, not changed:** at phone width (390 px) a unit page still scrolls
  sideways because its equipment panel is wider than the screen; this was
  already so before. The overview and the tab rows fit.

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

**Categories** come from a navigation config file, `configs/navigation.yaml`.
A host config can name its own with `web: { navigation: <file> }`; without one
it uses `configs/navigation.yaml`. The file starts with the proposed order:

```yaml
# Tab order on the simulator page (docs/NAVIGATION_DESIGN.md).
# Categories in display order. A unit is in the first category that lists
# its name under `units`, else the first that lists its equipment type.
# Within a category: the names under `units` first, in that order, then the
# rest in host config file order.
categories:
  - { name: Site,    types: [weather_station, gen_plant] }
  - { name: Plants,  types: [chw_plant, hw_plant] }
  - { name: Air,     types: [ahu_vav_econ, ahu, doas] }
  - { name: Zones,   types: [vav_rh] }
  - { name: Heating, types: [hw_unit_heater] }
  - { name: Drives,  types: [vfd_fan] }
```

| # | Category | Station 1 |
|---|---|---|
| 1 | Site | WX-1, GEN-PLANT-1 |
| 2 | Plants | CHP-1, HWP-1 |
| 3 | Air | AHU-1, DOAS-1 |
| 4 | Zones | VAV-1..6 |
| 5 | Heating | UH-1-SIM, UH-2-SIM |
| 6 | Drives | SF-1..4-VFD |

- Within a category, units keep **config file order** unless the category
  lists them under `units`. Config file order is the order the instructor
  wrote them in, and the order the CSV schedules list them.
- **Moving a unit to another category:** list it under that category's
  `units`, for example `units: [UH-1-SIM]` on Air to show a lab unit heater
  with the air units.
- **Unknown names and types:** a name under `units` that isn't on the host
  gets a warning at start-up. A type no category lists goes in an "Other"
  category at the end, in config order.
- The file is read at start-up, and checked: a category without a name, or a
  name used twice, stops the host with a message.

Without option 3, this alone gives:
`WX-1 GEN-PLANT-1 │ CHP-1 HWP-1 │ AHU-1 DOAS-1 │ VAV-1 … VAV-6 │ UH-1 UH-2 │ SF-1 … SF-4`,
with a thin divider between categories. Option 3 builds on this order.

## 3. Systems and sub-tabs (option 3)

### 3.1 What a system is

Every unit belongs to exactly one **system**, the group it is shown in.

1. **Air:** every air handler, the DOAS included, is its own system. Its
   children are the units with `served_by` naming it (VAV boxes). `oa_from` and
   `space_of` do **not** make children: DOAS-1 feeds AHU-1 but is its own
   system, with its own controller and plant connections.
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

`served_by` names one unit, so no unit has two parents.

**Station 1:**

```
Overview │ WX-1 │ GEN-PLANT-1 │ CHP-1 │ HWP-1 │ AHU-1 (7) │ DOAS-1 │ Unit heaters (2) │ Drives (4)
```

When AHU-1 is selected:

```
AHU-1 │ VAV-1 · VAV-2 · VAV-3 · VAV-4 · VAV-5 · VAV-6
```

The parent comes first, then its children in display order (category, then
config). Categories are separated by the same divider as in section 2.

### 3.2 Behaviour

- **System tab status dot:** the worst status of the system's units (red,
  then amber, then green, then grey). A count badge shows how many units have
  active faults, for example "AHU-1 (7) ●2".
- **Back to the overview from every unit:** the unit page header starts with
  a breadcrumb, `Overview › AHU-1 › VAV-3` (`Overview › CHP-1` for a one-unit
  system). Each part is a link: Overview opens the overview, and the system
  name opens the system's head unit (or its first unit for a shared system).
  The Overview tab stays first in the top row as well.
- **One-unit systems** (WX-1, CHP-1, DOAS-1 and so on) show no second row; clicking
  the system tab opens the unit directly.
- **Remembers the last unit:** going back to AHU-1 reopens the child you were
  on (kept per browser in `localStorage`; the page still works without it).
- **URLs stay the same:** `#VAV-3` opens AHU-1's row with VAV-3 selected, so
  existing links and bookmarks keep working.
- **Links from the drawings:** where a page already draws another unit,
  clicking it opens that unit:
  - the DOAS inlet on AHU-1's drawing (opens DOAS-1, another system);
  - "from AHU-1" on DOAS-1's drawing (opens AHU-1);
  - the connected-unit names in the HW plant's branch table;
  - the "VAV boxes" rows on AHU-1's page (open the first box).
- **Small screens:** both rows wrap as the tabs do today.

### 3.3 Data

`summary()` gains `category`, `system` and `parent` (the parent unit's name, or
null). `host_state()` adds a `systems` list:

```json
{"name": "AHU-1", "units": ["AHU-1", "VAV-1", "...", "VAV-6"], "head": "AHU-1"}
{"name": "Unit heaters", "units": ["UH-1-SIM", "UH-2-SIM"], "head": null}
```

`head` is the unit the system is named after; it is null for a shared system.
The page builds both rows from this list, so the rules in 3.1 live in one
place, with the navigation file: a new `hvacsim/navigation.py`, next to `connections.py`, and they are
tested there.

## 4. Overview page (option 5)

The first top tab, **Overview**, is a grid with one card per system, in
display order.

```
┌ AHU-1 ───────────────────────── ● ┐ ┌ CHP-1 ─────────────────────── ● ┐
│ SAT 55.2 °F · static 1.48" ·      │ │ CHWS 44.1 °F · 212 tons · dP     │
│ 18,400 cfm · occupied             │ │ 12.0 psi · 2 chillers            │
│ ─────────────────────────────────  │ └──────────────────────────────────┘
│ ● VAV-1    72.4 °F · 640 cfm       │ ┌ GEN-PLANT-1 ────────────────── ● ┐
│ ● VAV-2    73.0 °F · 480 cfm   ⚠1  │ │ utility OK · 0 sets · 410 kW     │
│ ...                               │ └──────────────────────────────────┘
└───────────────────────────────────┘ ┌ DOAS-1 ─────────────────────── ● ┐
                                      │ SAT 70.1 °F · 4,480 cfm · 20 rpm │
                                      └──────────────────────────────────┘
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

1. **`hvacsim/navigation.py` and `configs/navigation.yaml`:** categories,
   display order, systems (the 3.1 rules) and the `system` instance key, with
   unit tests: station 1, `units` lists, unknown names and types, a bad file,
   the one-unit and shared-system cases.
2. **Runner and web:** `summary()` fields, `host_state()["systems"]`, `KEY` on
   each model, `/api/overview`. Tests for the API.
3. **Page:** two-row navigation, breadcrumb back to the overview, remembered
   child, hash links, drawing links.
4. **Overview view:** cards, host strip, Clear all faults.
5. **Docs:** README page section, CHANGE_ORDERS (navigation file, `system`,
   `overview` keys), screenshots; a Playwright check that every tab and card
   opens its unit with no console errors.

No model, BACnet or golden trace change, so the existing suite is the
regression check, plus the new tests.

## 6. Questions for review: answers

1. **Category order.** **Decided:** a navigation config file
   (`configs/navigation.yaml`, section 2), starting from the proposed order:
   Site, Plants, Air, Zones, Heating, Drives.
2. **Weather and generators.** **Default kept:** WX-1 and GEN-PLANT-1 are
   separate top tabs.
3. **DOAS-1 placement.** **Decided:** every air handler is its own system,
   DOAS-1 included. Only `served_by` (VAV boxes) makes children (section 3.1).
4. **Shared systems.** **Default kept:** two or more standalone units of one
   category become one system ("Unit heaters", "Drives"); a single one stays
   its own top tab.
5. **Bench drives.** **Default kept:** SF-1..4-VFD stay in "Drives", not under
   AHU-1. Station 1 can move them with `system: AHU-1` if that matches the lab.
6. **Overview as the landing page.** **Default kept**, and **every unit page
   links back to the overview** with a breadcrumb (section 3.2). The page opens
   on Overview when the URL names no unit; a `#unit` link still opens that unit.
7. **Key values.** **Default kept:** the table in section 4, set in each
   model's `KEY` with a per-instance `overview:` override.
8. **Clear all faults on the overview.** **Default kept:** yes, with a
   confirm dialog.
9. **Hidden units.** **Default kept:** none hidden; no `hidden` key.
10. **System tab badge.** **Default kept:** unit count in brackets plus a red
    fault count when any.
