# AERCO Benchmark 4000 boiler simulator

The AERCO Benchmark 4000 condensing boiler with the Edge [i] controller, behind
the boiler interface (`hvacsim/models/components/boilers/aerco_bmk.py`). The
design is in [AERCO_BMK_DESIGN.md](AERCO_BMK_DESIGN.md).

**Source documents:**
- AERCO *Edge Controller Communications Manual*, OMM-0140: sections 2, 4, 5
  and 6 (BAS menus, BACnet objects tables 4-1 / 4-2, Modbus point list tables
  5-1 / 5-2, fault / status codes table 6);
- AERCO *Benchmark 750-6000 with Edge [i] Operation-Maintenance Manual*,
  OMM-0145 GF-218: sections 2, 3, 4.8 and 5 (menus, start sequence, start /
  stop levels table 3-1a, BMK4000 valve table 3-7a, over-temperature switches,
  safety tests).

Values not in either manual are marked *(A)*.

## Choosing it

| Model (CSV `model` column) | Integration |
|---|---|
| `aerco_bmk` | BACnet, tables 4-1 (AI, read only) and 4-2 (AV, read / write) |
| `aerco_bmk_modbus` | Modbus TCP, tables 5-1 (input registers) and 5-2 (holding registers), with a `unit_id` column; the hot water plant's Modbus server, port 5022 |

**Station 1:** B-3 is an `aerco_bmk` (device 4010053, MAC 53), next to the
two Crests. The `hw_plant` template's built-in layout stays all Crest.

**Ratings in `boilers.csv`:** BMK4000 natural gas, `input_mbh 4000`,
`turndown 15` (267-4,000 MBH input, 232-3,800 MBH output).

**Settings** (CSV columns, or the plant's `boiler: {aerco_bmk: {...}}`):

| Setting | Default | Meaning |
|---|---|---|
| `bms_type` | `rate` | the plant's `boiler_bms_mode`: `rate` = Direct Drive, `setpoint` = Remote Setpt |
| `bas_temp_format` | `F` | BAS Temp Format; `C` puts every temperature object in °C (CSV column only) |
| `allow_system_disable` | `true` *(A)* | Remote Disable Code 85 is obeyed |
| `bas_timeout_s` | 60 *(A)* | BAS Comm Timeout |
| `failsafe_sp` | 140 °F *(A)* | Unit Failsafe Setpoint (60-160 °F) |
| `demand_offset_f`, `shutoff_delay_f` | 0 / 10 °F *(A)* | setpoint-mode start and stop band |
| the AV settings by key (`sh_sp`, `temp_hi_limit`, `aux_delay`, `purge_s`, …) | see below | power-up values of the AV objects |

## Controlling it from the ALC

There is **no enable point**. What the Edge listens to is set by two AVs:

| Object | Value | Meaning |
|---|---|---|
| AV12 `SH Operating Mode` | 2 Direct Drive (power-up value in `rate`) / 1 Remote Setpt | 0 Constant Setpt, 3 Combination and 4 Outdoor Reset run as Constant *(A)* |
| AV13 `Remote Signal` | **3 BAS** | any other value: there is no signal wired, so the unit shows 39 / 40 |
| AV1 `Net Direct Drive` | air/fuel valve position, % | Direct Drive. Above 100 (the object accepts 0-9999): 39 "out of range" |
| AV0 `Net Remote Setpt` | °F | Remote Setpt; clamped to AV18 / AV19 Setpoint Low / High Limit (60 / 200 °F *A*) |
| AV80 `Remote Disable Code` | 0 enable, **85 disable** | the only two values accepted; 85 shows warning 98 and Unit Status 0 |

**Direct Drive start and stop** (table 3-1a, BMK4000):
- The unit **starts when the command reaches the Start Level, 27 %**, and
  **stops at the Stop Level, 23 %**. Between them it keeps firing at the
  command.
- An ALC that writes 20 % to "idle" a boiler turns it off; one that writes
  25 % to a stopped boiler does not start it.
- The valve is **not linear in input** (table 3-7a): 50 % valve = 30.1 %
  input, 70 % = 59.7 %, 23 % = 5.7 %.
- Max Valve Position (AV21, 100 %) caps the command. After a stop the unit
  waits the On Delay (AV49, 30 s *A*) before it may restart.

**Remote Setpt:** the Edge runs its own PID on its outlet (proportional band
70 °F, integral 1 repeat/min *(A)*). It starts when the PID output reaches
the Start Level with the outlet below setpoint − Demand Offset, and stops
above setpoint + Shutoff Delay Temp.

**BAS Comm Timeout:**
- If no BAS write arrives for 60 s *(A)*, the unit goes to its **Unit Failsafe
  Mode** (AV24):
  - 0 **Shutdown** (default): it stops and shows **39** Direct Drive Signal
    Fault (or **40** Remote Setpt Signal Fault). Unit Status 5.
  - 1 **Constant Setpt**: it fires to the Unit Failsafe Setpoint (140 °F
    *A*). Unit Status 4 Auto.
- After 5 minutes it also shows warning **105** No BAS Communication.
- When writes resume, 39 / 40 clear by themselves ("Fault" type).
- The demo logic refreshes every 20 s. An ALC that writes only on change
  will drop the boiler out after a minute.

**Out-of-range writes are refused**: BACnet answers `value-out-of-range`,
Modbus exception 03. The ranges are table 4-2's Min / Max (e.g. SH Setpoint
20-245 °F, Temperature High Limit 40-210 °F, Purge Timer 5-60 s).

**Writable settings:** the setting AVs (limits, timers, levels) change the
boiler's behaviour as on the real Edge. Their relinquish defaults are the
settings above.

## What it reports

- **AI0 `Message Code`**: one code, table 6 numbering. In priority: a "Fault,
  Reset" code, a "Fault" code, 1 Disabled, 25 Loss of Power, a warning, then
  the sequence message.
- **AI1 `Unit Status`**: 0 Disabled, 1 Standby, 3 Remote (firing on BAS
  command), 4 Auto (Constant / failsafe), 5 Fault.
- Temperatures (°F, 0.1): AI2 `Outlet:`, AI3 `Lower Inlet:`, AI4 `Air
  Inlet:`, AI6 `Exhaust:`; AI5 / AI7 read 0 (no outdoor or feed-forward sensor
  on this site *A*).
- AI8 `Current Valve Position:`, AI17 `PID Output` (Valve Position In), AI18
  `SET Valve Position`, AI15 `Flame Strength:` %, AI16 `Active Setpoint
  Temp:`, AI9 `O2:`, AI64 `Manifold Gas Pressure` *(A values)*.
- AI11 `Run Cycles:`, AI13 `Run Hours:`.

## Start sequence (OMM-0145 section 3)

| Step | Message code | Time |
|---|---|---|
| Auxiliary Delay, then the Delayed Interlock (louver end switch) must be closed | 38 Wait *(A: the code)* | AV23, 30 s *(A)* |
| Purge, valve 100 % | 4 Purging | AV44, 7 s *(A)* |
| Valve to the Ignition Position (AV46, 45 %), spark cleaning | 70 Cleaning Igniter | 7 s |
| SSOV proves open | 69 Pre Ignition | 1 s *(A)* |
| Ignition trial: up to 4 s for flame | 5 Ignition Trial | flame at 1.5 s *(A)* |
| Flame for 2 s, then the Low Fire Timer at the ignition position | 6 Flame Proven | AV25, 2 s *(A)* |
| Warm-up at the ignition position, **first start after power-up only** | 7 Warmup | 2 min |
| Modulation to the command | 6 Flame Proven | 1 %/s *(A)* |
| Stop: Post Purge (AV45, 0 s *A*), On Delay, Pump Off Delay (AV22, 2 min *A*) | 2 Standby | |

## Faults (table 6)

"Fault" codes clear by themselves; "Fault, Reset" codes need **CLEAR** on the
Edge once their cause has gone (the web page's CLEAR key).

| Condition | Code | Type |
|---|---|---|
| Over-temperature limit switch (210 °F, OMM 4.8) or `high_limit_trip` | 8 High Water Temp Switch Open | Fault, Reset |
| `lwco_trip` | 9 Low Water Level | Fault, Reset |
| Gas pressure lost (plant gas, `gas_pressure`), purge onwards | 10 Low Gas Pressure Fault | Fault, Reset |
| Remote Interlock (flow switch) open with a call for heat *(A: only with a call)* | 12 Interlock Open | Fault |
| Delayed Interlock (louver) not closed after the Auxiliary Delay, or lost while firing | 13 Delayed Interlock Open | Fault, Reset |
| `gas_valve`: SSOV does not prove open | 20 SSOV Fault During Ignition | Fault, Reset |
| `ignition_fail`: no flame in the trial | 22 Flame Loss During Ignition | Fault, Reset |
| `flame_unstable`: flame lost while running → 50 WaitFault Purge (15 s), 51 Wait Retry Pause (30 s), 49 Wait Ignition Retry; a second loss within 10 min *(A)* | 23 Flame Loss During Run | Fault, Reset |
| Power returns after an outage (shown until the unit fires again) | 25 Loss of Power | Fault (does not stop it) |
| BAS Comm Timeout with Failsafe Shutdown; Remote Signal not BAS; Direct Drive > 100 | 39 / 40 | Fault |
| Outlet sensor open / shorted | 42 Outlet Temp Sensor Fault | Fault |
| Outlet ≥ Temperature High Limit (AV20, 200 °F *A*); clears 5 °F below *(A)* | 44 High Water Temp | Fault |
| Exhaust ≥ 210 °F / ≥ 230 °F *(A: Exhaust Safety, polypropylene vent)*; `flue_blocked`, `hx_scaled` | 54 warning / 55 Exhaust Temp High (Fault, Reset) | |
| Inlet sensor shorted / open | 56 / 57 | **Warning: keeps firing** |
| 200 starts in 24 h *(A)* | 71 Too Many Cycles In 24 Hours | Fault |
| Remote Disable Code 85 | 98 BAS System Disable | Warning |
| no BAS write for 5 minutes | 105 No BAS Communication | Warning |

**One change from the design note:** the design assumed one ignition retry
before 22. OMM-0145's safety test (section 5) shows a unit with no flame at
ignition going straight to "Flame Loss During Ign", so there is no retry at
ignition. The retry cycle applies to a flame lost while running.

**Instructor faults:** the Crest's generic names all work (`b3_ignition_fail`,
`b3_lwco_trip`, …), plus `b3_gas_pressure`, `b3_louver_fail` and
`b3_comm_loss` (the Edge's BAS port offline).

## Modbus (`aerco_bmk_modbus`)

- **Input registers** 30001 Message Code … 30019 SET Valve Position, 30044
  Communication Address, 30065 Manifold Gas Pressure, 30148 Software Version
  (×100 *A*), 30152 Fuel Type, 30153 Unit Mode.
- **Holding registers** 40001 Net Remote Setpt, 40002 Net Direct Drive, 40005
  SH Setpoint, 40013 SH Operating Mode, **40016 Remote Signal** (as table 5-2
  lists it), 40019-40026, 40045-40050, 40081 Remote Disable Code.
- Temperatures in whole °F, O2 ×100 *(A)*.
- **Run Cycles and Run Hours are 32-bit:** 30012-30013 and 30014-30015, high
  word first *(A: table 5-1 lists them at 30013 / 30015)*.
- Out-of-range writes: exception 03. Unlisted registers: exception 02.

## Web page

The hot water plant page shows the AERCO's own heading, message code and
Unit Status, then:
- **Edge:** what the boiler is acting on right now, for example "valve from
  the BAS: Net Direct Drive 60 %", "BAS TIMEOUT → off (fault 39)", "BAS
  disabled (Remote Disable Code 85)", or "no remote signal: Remote Signal is
  Network, BAS needed";
- **Mode:** the Operating Mode / Remote Signal objects as written;
- valve position (command and actual), flame strength, exhaust, efficiency,
  hours and cycles. Panel keys:
**Enable / Disable** (the Edge's switch: 1 Disabled) and **CLEAR**.

## Not modelled

BST cascade (the Edge's own sequencing), O2 trim, Combination and Outdoor
Reset modes, DHW, the analog Remote Signal inputs, Slow Shutdown. Nothing has
been tested against a real Edge controller.
