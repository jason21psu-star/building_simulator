# HW plant loop pressures: design

Status: **built** (2026-12-05). The owner accepted every default in
section 6. Section 8 records what was built.

## 1. What was reported (2026-12-05)

Testing on HWP-1: the loop pressure only changes with temperature, not with
secondary pump speed or load valve position.

## 2. What the simulator does today

HWP-1 was run with AHU-1 and the six VAVs. Only the secondary pump speed and
AHU-1's HW valve were changed:

| Test | `hw_loop_press` | Plant DP (`hw_dp`) | Secondary flow |
|---|---|---|---|
| SHWP-1 at 40 % → 70 % → 100 % | 13.22 → 13.18 psi | 3.3 → 10.1 → 27.7 psi | 317 → 554 → 657 gpm |
| AHU-1 HW valve 0 % → 100 % | 13.15 → 13.13 psi | 27.2 → 24.4 psi | 668 → 723 gpm |
| SHWP-1 off | 13.12 psi | 0 psi | 2 gpm |

- **`hw_loop_press` is the pressure at the expansion tank connection**
  (`HW_PLANT_DESIGN.md` section 8): fill pressure plus thermal expansion. The
  tank connection is the point of no pressure change, so pump speed and
  valves correctly don't move it. The small drift is the loop cooling.
- **Nothing else in the model is a pressure.** The model doesn't say where
  the tank connects, and calculates no gauge pressure anywhere else. So no
  sensor responds to the pumps. That is what was seen.
- **Plant DP and flow respond correctly** to pump speed and valves.

### Branch flow follows the HW supply temperature (checked, no change)

The owner asked whether branch flow rises as the loop temperature falls below
setpoint (the valves open to deliver the same load) and falls as it rises.
The aggregate "rest of the building" coil bank on each branch (55 % East,
45 % West of the design load) finds the flow it needs for its load at the
current supply temperature, and positions its valve for that flow. A run of
the full demo, at a fixed building load (60 %), with the reset setpoint
stepped:

| HW supply | East valve | East flow | East load met |
|---|---|---|---|
| 151 °F (rising) | 87 % | 422 gpm | 2,640 of 2,640 MBH |
| 160 °F | 75 % | 353 gpm | 2,636 of 2,640 MBH |
| 130 °F | 100 % | 429 gpm | 2,186 of 2,640 MBH |

Flow rises as the supply temperature falls and drops as it rises. The West
branch behaves the same. At 130 °F and this load the valves are wide open and
the load can't be met, as a coil sized for 160–180 °F water would behave.
**No change is proposed.**

## 3. Owner's answers so far

| Question | Answer |
|---|---|
| Where does the expansion tank connect? | No comment: **secondary pump suction** ("pumping away"), the usual arrangement. |
| Move `hw_loop_press`, or add sensors? | **`hw_loop_press` stays at the tank; add new pressure sensors.** |
| Branch flow vs supply temperature | Wanted as described; already works (section 2). |
| Anything else in the HW physics? | No comment. |

## 4. Proposal: gauge pressure around the secondary loop

The expansion tank sets the pressure where it connects, the secondary pump
suction header. Every other pressure is that plus pump head, minus pipe
friction along the way:

```
 tank ──┐
        ▼  P_suct = P_tank
   [SHWP-1..3] ── discharge header  P_dis = P_tank + H_pump
        │                 │  supply main + riser: half the loop friction (A)
        │                 ▼
        │        branch end, supply side  P_remote = P_dis − ½·(main + riser loss) − elevation
        │                 │  hw_remote_dp across the branch end
        └── return ◄──────┘  back to P_tank at the suction
```

| Quantity | Formula (psi) | Responds to |
|---|---|---|
| `P_tank` | fill pressure + thermal expansion (today's `hw_loop_press`, unchanged) | temperature, waterlogged tank |
| Suction header `P_suct` | `P_tank` | temperature |
| Discharge header `P_dis` | `P_tank + H_s / 2.307`, where `H_s` is the running secondary pumps' head from the pump curves | temperature, pump speed, pumps running, valve positions (pump curve) |
| Branch remote, supply side `P_remote` | `P_dis − (r_main·Q_s² + r_riser·Q_b²) / 2 / 2.307 − elevation_ft / 2.307` | all of the above, plus that branch's flow |

- **(A)** The main and riser friction is split equally between the supply
  and return sides.
- With the pumps off, every pressure equals `P_tank` (less elevation at the
  branch end).
- As the load valves close, the pump rides up its curve: `P_dis` rises and
  friction falls, so `P_remote` rises more. As the speed rises, both rise.
- The hydraulics are already solved every step, so the pressures follow the
  pumps and valves at once. The sensors get the same small noise as
  `hw_loop_press`.
- `hw_loop_press`, `hw_dp` and every existing signal are unchanged; the
  golden traces must still match.

### New sensors (Q1)

| Point (base name) | Where | BAS controller | Range |
|---|---|---|---|
| `hw_suct_press` | Secondary pump suction header | 242002 (secondary, with `hw_loop_press`) | 0-100 psig |
| `hw_dis_press` | Secondary pump discharge header | 242002 | 0-100 psig |
| `hw_remote_press` | Each branch end, supply side, next to `hw_remote_dp` | 242011 East, 242012 West | 0-100 psig |

They are written into the BAS like the other sensors (Mode A,
out-of-service inputs). After the build, `configs/bas_points.csv` gets their
rows with station 1's `_1` names (`hw_suct_press_1`, …). The `header_sensors`
setting already lets an instructor move a header sensor to another controller.

### Page

The HW plant drawing shows the suction and discharge pressures at the
secondary pumps, and each branch's remote pressure next to its remote DP.

## 5. Faults

- **Sensor failed** (Q3): one fault per new sensor
  (`hw_suct_press_failed`, `hw_dis_press_failed`, `<branch>_hw_remote_press_failed`):
  the transmitter reads 0 psi, as a broken 4-20 mA loop below range would,
  like the existing failed-flow-meter faults.
- **Existing faults now show up in the pressures too:**
  - pump faults (worn impeller, cavitation, seized) through `H_s`;
  - air in loop through the flows;
  - waterlogged tank through `P_tank`, so every sensor swings with temperature.

## 6. Review questions

**Q1. Which new sensors?**
Default: **all three** in section 4: suction header, discharge header, and
one remote pressure per branch.

**Q2. Branch elevation.**
A remote gauge on an upper floor reads less, by the static head of the
riser.
Default: **an `elevation_ft` column in `hw_branches.csv`**, blank = 0 (same
level as the plant). The station 1 branches stay at 0 unless you give
heights.

**Q3. Sensor-failed faults for the new sensors.**
Default: **yes**, reading 0 psi when failed.

**Q4. Physical cavitation.**
Should the existing cavitation fault come from the calculated suction
pressure (low tank pressure → low suction → cavitation)?
Default: **no**. At 12 psig fill the suction never gets near the water's
vapour pressure, so it would need a new "loss of fill pressure / leak" fault
to matter. The cavitation fault stays an instructor fault. This can be a
later change.

**Q5. Primary loop pressures** (primary pump discharge, boiler inlet).
Default: **no**. The question was about the secondary loop; the primary
pumps run constant speed per boiler.

**Q6. CHW plant.**
CHP-1 has no loop pressure sensor at all.
Default: **not in this change**; it can follow the same pattern later.

## 7. Build plan

1. Pressure calculation in `hw_plant.py` after the hydraulic solve. The new
   noise draws come after the existing ones, so existing signals don't
   change.
2. New sensors and points (`hw_suct_press`, `hw_dis_press`,
   `hw_remote_press`), the `elevation_ft` column, and the faults.
3. HW plant page: show the new pressures.
4. Refresh `configs/bas_points.csv` and set the new rows to `_1` names.
5. Tests:
   - pumps off: every pressure equals `P_tank`;
   - discharge minus suction equals the pump head;
   - speed up: discharge and remote rise;
   - closing the load valves: discharge and remote rise;
   - hotter loop: every pressure rises by the same amount;
   - elevation lowers only the remote reading;
   - failed sensors read 0;
   - golden traces unchanged.
6. Docs: `HW_PLANT_DESIGN.md` section 8 and the point list, the README's HW
   plant table, and as-built notes here.
7. Work on a branch; merge to `main` after your review.

## 8. As built

- **Defaults taken:**
  - Q1: all three sensors;
  - Q2: `elevation_ft` column, blank in station 1;
  - Q3: failed faults read 0;
  - Q4–Q6: no change.
- **Pump head:** the secondary header head `H_s` comes from the same pump
  solve that gives the secondary flow, so the discharge pressure is
  consistent with the flow every step. With the secondary flow under 1 gpm,
  the head and friction are taken as 0, so every pressure reads `P_tank`.
- **Noise:** the new sensors draw their noise (σ 0.05 psi) from a separate
  random stream. Existing signals are unchanged and the golden traces still
  match.
- **Points:** the new points are added after the existing ones on 242002 and
  242011 / 242012. `configs/bas_points.csv` has four new rows with `_1` names:
  - `hw_suct_press_1`;
  - `hw_dis_press_1`;
  - `hw_remote_press_1` (East and West).

  The file now has 298 rows.
- **Page:**
  - The loop pressure row reads "tank · secondary pump suction · discharge".
  - The branch table has a "Remote psig" column.
- **Truth signals:** `suct_press`, `dis_press`, `<branch>.press`.
- **Tests:** `tests/test_hw_pressure.py` (9 tests).
- **Measured on station 1** (HWP-1 with AHU-1 and the VAVs, psig):

  | Test | Tank / suction | Discharge | East branch end |
  |---|---|---|---|
  | SHWP-1 at 40 % | 13.2 | 16.5 | 15.2 |
  | SHWP-1 at 70 % | 13.2 | 23.3 | 19.1 |
  | SHWP-1 at 100 % | 13.2 | 41.0 | 35.1 |
  | AHU-1 HW valve 0 % → 100 % (pump at 100 %) | unchanged | 40.4 → 37.5 | 34.3 → 30.1 |
  | SHWP-1 off | 13.1 | 13.1 | 13.1 |
