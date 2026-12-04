# Vendor-neutral BAS points: design

Status: **for final review**. The questions in section 6 are answered
(2026-12-04): Q3 changed, every other default accepted. The build starts after
this review.

## 1. What is asked

1. The BACnet object names of every point the simulator **writes into the
   controller** must be configurable, preferably in a CSV file. ALC names
   points with a trailing `_1`; other vendors don't. The simulator must be
   vendor agnostic.
2. Rename the unit heaters `UH-1-SIM`, `UH-2-SIM` to `UH-1`, `UH-2`.
3. Replace references to ALC with **BAS** throughout, so nothing in the
   simulator assumes one controls vendor.

## 2. Today

- The simulator writes **294 points** into the controllers on station 1
  (sensors, statuses, amps, alarms). It finds each one by object name.
- The names come from three places:
  - templates, `controller.writes` (`object_name: "ma_temp_1"`);
  - `controller.add_writes` on an instance in `station-1.yaml`;
  - the plants, which generate names from the CSV tags in code
    (`PCHWP-2` → `pchwp2_amps`).
- `bacnet_io.alc_name()` appends `_1` to every name that lacks it. That rule
  is ALC's and is built into the code, so another vendor's lab can't turn it
  off.
- Each point is already uniquely identified by **unit + signal**
  (`AHU-1, ma_temp`; `HWP-1, b1_alarm`). There are no duplicates on station 1.
- "ALC" appears 359 times:
  - code: `mockalc.py`, `tools/mock_alc.py`, `alc_name`, `ALC-DEMO-…` device names;
  - the web page: "Controller link (simulator writes to ALC)", "ALC object", "I/O for ALC 241001";
  - configs and comments;
  - user docs and design docs.

  No config **key** contains "alc", so existing YAML keeps working.

## 3. Proposal: the BAS points file

One CSV per host lists every point the simulator writes into the BAS, with the
object name to look for:

```
# configs/bas_points.csv  (station 1: ALC's _1 naming)
unit,signal,object_name,object,description
AHU-1,ma_temp,ma_temp_1,,Mixed air temperature
AHU-1,sa_temp,sa_temp_1,,Supply air temperature
UH-1,fan_amps,fan_amps_1,,Fan amps (CT 0-10 A)
HWP-1,b1_alarm,b1_alarm_1,,B-1 alarm contact
CHP-1,ch1_chw_vlv_open,ch1_chw_vlv_open_1,,CH-1 CHW isolation valve open end switch
VAV-1,zone_temp_1,zone_temp_1,,Zone temperature
```

| Column | Meaning |
|---|---|
| `unit`, `signal` | Which point. Together they are the key. |
| `object_name` | The BACnet object name the simulator looks up in that controller. |
| `object` | Optional fixed object ID instead of a name (e.g. `analog-input,7`), for a BAS that doesn't serve names well. Already supported in the YAML; the CSV exposes it. |
| `description` | Free text for the person filling in the sheet. |

There is **no controller column** (Q3). Which controller a point is written
to is set only where it is today: the instance's `controller:` in the YAML,
`controller_device` in `vav_schedule.csv`, and the plant CSVs. The CSV can
therefore never disagree with the YAML. To see which controller holds a
point, use the unit page's controller link table, which lists each point
with its controller and object name.

- The host config names the file: `host: { bas_points: bas_points.csv }`.
- The templates and plant code keep a **base name** with no vendor convention
  (`ma_temp`, `fan_amps`, `b1_alarm`). The `_1` rule is removed from the code.
- At startup, each point's name is taken from its CSV row. A point with no row
  uses its base name and is reported (Q4).
- A row for a point that doesn't exist (a typo in `unit` or `signal`) stops
  the host with an error that names the row (Q5).
- **Making the file:**

  ```bash
  python -m hvacsim configs/station-1.yaml --export-bas-points configs/bas_points.csv
  ```

  This writes a row for every point, keeping the names of existing rows and
  adding new points with their base name. It is run after adding equipment,
  and the instructor then edits the names in a spreadsheet. (Q6)
- Station 1's file is generated with today's `_1` names, so the lab behaves
  exactly as it does now.
- The web page's controller link table already shows each point's object
  name and controller; it will also say which points have no row in the
  file.

## 4. ALC → BAS

The term is **BAS**: the building automation system and its controllers.

| Where | Change |
|---|---|
| Code | `mockalc.py` → `mockbas.py`; `tools/mock_alc.py` → `tools/mock_bas.py`; `alc_name` removed; demo controllers named `BAS-DEMO-240104`; comments and log text. |
| Web page | "Controller link (simulator writes to BAS)", "BAS object", "Demo BAS controllers", "Commands (BAS writes to simulator)", "I/O for BAS 241001". |
| Configs | Comments in templates and `station-1.yaml`. |
| Docs | README, user docs, `CHANGE_ORDERS.md`; design docs per Q9. |
| Tests | Names and comments. |

Vendor names that belong to the **equipment** stay: ABB, Yaskawa, YORK,
Trane, Lochinvar, AERCO, Cummins and Caterpillar point lists are what the real
products serve.

## 5. Unit heater rename

- `UH-1-SIM` → `UH-1`, `UH-2-SIM` → `UH-2`: in `station-1.yaml`,
  `navigation.yaml`, the README, `CHANGE_ORDERS.md`, `NAVIGATION_DESIGN.md`,
  the tests and the golden trace (unit names only; the recorded values don't
  change).
- **The instance name is also the BACnet device object name**, so the BAS
  will discover devices 4010001 and 4010002 as `UH-1` and `UH-2`. See Q8.

## 6. Review questions

**Q1. One file per host, or one per unit type?**
**Answer: one file per host** (default accepted): `configs/bas_points.csv`,
294 rows on station 1. It's one sheet for the instructor to fill in, sortable by unit or
controller. The alternative is a file per template, next to the equipment
CSVs.

**Q2. Should the simulator's own objects and vendor object lists be in the CSV too?**
These are the field-wiring objects the BAS writes (`HWV_CMD`, `ma_dmpr`), the
monitor points, and the drive, chiller and boiler point lists.
**Answer: no** (default accepted), only the points the simulator writes into the BAS. The
simulator's objects are discovered by the BAS, so their names never need to
match a program. The vendor lists must match the manuals.

**Q3. Should the `controller` column be information only, or a setting?**
Proposed: information only. **Answer: neither. Drop the column.** The
unit-to-controller association stays outside `bas_points.csv` (YAML,
`vav_schedule.csv`, plant CSVs), so a mismatch is impossible.

**Q4. A point with no row in the CSV:**
**Answer: use its base name** (default accepted), log one warning listing every missing point,
and mark it on the page. The host still starts, so adding equipment doesn't
stop the lab. The alternative is to refuse to start.

**Q5. A row for a point that doesn't exist:**
**Answer: refuse to start** (default accepted) and name the row (likely a typo or a renamed
unit).

**Q6. The `--export-bas-points` command:**
**Answer: yes** (default accepted), as in section 3. It keeps edited names and adds new points.
Rows for points that no longer exist are dropped, and the command lists them.

**Q7. A host-wide naming rule** (e.g. `bas: { name_suffix: "_1" }`) **as a shortcut instead of the CSV?**
**Answer: no** (default accepted). The CSV is the one place names live; the export fills it.

**Q8. Unit heater device names.**
The simulator devices become `UH-1` / `UH-2`. If a trainee's controller for
the unit heater is also named `UH-1`, the BAS will have two devices with the
same name. BACnet expects device names to be unique, and WebCTRL may flag it.
**Answer: rename as asked** (default accepted). The CSV doesn't affect this; the
`name:` in `station-1.yaml` is still the setting if it ever needs to change.

**Q9. Design docs:**
They record decisions and say "ALC" throughout (AHU_DESIGN alone 30 times).
**Answer: replace ALC with BAS in the design docs too** (default accepted), except where the text
is about ALC specifically (e.g. the reason station 1 uses `_1`).
`project_history.md` keeps its history and gets a note.

**Q10. Is there any mention of ALC left in the README?**
**Answer: one line** (default accepted) saying station 1's names follow the lab BAS's `_1`
convention, set in `bas_points.csv`. Nothing else.

## 7. Build plan

1. ALC → BAS rename (code, page, configs, docs, tests). Behaviour unchanged;
   golden traces must match.
2. Unit heater rename, including the golden trace's unit names.
3. The BAS points file:
   - base names back in the templates; `alc_name` removed;
   - CSV loader with checks (Q4, Q5) and the export command (Q6);
   - `configs/bas_points.csv` for station 1 with today's names;
   - the page marks points with no row.
4. Tests:
   - the station-1 file gives exactly today's 294 names;
   - a missing row falls back to the base name and is reported;
   - a bad row stops the host;
   - the export keeps edited names;
   - a host with no file uses base names (a vendor without `_1`).
5. README and `CHANGE_ORDERS.md` ("CO-6: rename the BAS points"); as-built
   notes here.
6. Work on a branch; merge to `main` after your review.
