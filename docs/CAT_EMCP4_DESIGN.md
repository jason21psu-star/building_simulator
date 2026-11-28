# Caterpillar generator set with EMCP 4.4: design (for review)

Status: **built** (user doc: [GENSET_CAT_EMCP4.md](GENSET_CAT_EMCP4.md)).
All seven questions in section 7 were built with their proposed defaults.
Changes while building:
- **SPN / FMI:** the *(A)* generator-protection codes were aligned with the
  J1939 SPN names: voltage 2440-0 / 2440-1 (not 2448), overcurrent 2448-0,
  overload 2452-15, breaker failure to close 3545-7; charger AC failure and
  sync timeout use proprietary SPNs (520192 / 520193, FMI 31).
- **Alarm Group 3:** bit 9 is high battery voltage in both columns (shutdown in
  column 1, warning in column 2). Not modelled.
- **Warnings clear themselves** when their condition goes; shutdowns latch
  (Present) until Reset Event *(A)*.
- **No SCADA access:** reads answer exception 03, writes 04 *(A)*.
- The event log lists the newest event first, and its 14 registers are in the
  guide's order 13 → 0 from the lowest address *(A)*.

This is the second genset behind the
genset interface ([EQUIPMENT_INTERFACE_DESIGN.md](EQUIPMENT_INTERFACE_DESIGN.md)),
next to the Cummins PowerCommand 3.3. It is one new file,
`components/gensets/cat_emcp44.py`, registered as `cat_emcp44`. It must pass
the genset conformance tests.

**Source document:** Caterpillar *EMCP 4 SCADA Data Links, Application and
Installation Guide* (©2010):
- section 4: addressing, function codes, data interpretation, security;
- section 5: data points, start/stop control, events, load shed;
- section 6: exception responses, invalid data;
- section 7: examples;
- Appendix A: register data.

Not provided: the EMCP 4 operation manual (start / crank / cooldown
setpoints) and the Diagnostic Trouble Code list (SPN / FMI per event).
Values from those are marked *(A)*.

## 1. What a trainee meets that differs from the Cummins

| | Cummins PC 3.3 (A029X159) | Cat EMCP 4.4 (SCADA guide) |
|---|---|---|
| Connection | behind a Modbus gateway (unit IDs, 40-register blocks) | **native Modbus TCP** on the EMCP 4.4 (and RS-485); FC 3 / 6 / 16 only, up to **125** registers per read |
| Register numbering | 40010 … | **decimal addresses from 1**, e.g. Engine rpm (203). "PDU addressing" adds 40,000 (40203). On the wire, address − 1 |
| Scaling | small integers, ×0.1 / ×0.01 | J1939-style: **resolution + offset** (temperatures 0.03125 °C/bit − 273 °C; oil 0.125 kPa/bit; rpm 0.125 rpm/bit; frequency 1/128 Hz/bit; power **32-bit, 1 W/bit, offset −2,000,000,000 W**; percent 0.0078125 %/bit − 251 %; power factor 1/16384 − 1.0) |
| Start | Remote Start 40300 | **Engine Control Switch Command (302)**: 0 STOP, 1 AUTO, 2 RUN. **Remote Initiate Command (1055)**: start in AUTO. **Emergency Stop Command (1056)** |
| Run state | 40011 sequence state | **Automatic Start/Stop State (206)**: 0 INIT, 1 PRE_CRANK, 2 STARTING, 3 RUNNING, 4 PRE_COOLDOWN, 5 COOLDOWN, 6 STOPPING, 7 STOPPED, 8 IDLING |
| Faults | fault code + NFPA 110 bitmaps | **J1939 SPN / FMI events** in the **event log** (40 entries × 14 registers from 1500), **Alarm Group** bit registers (342-356), event count (334), lamp status (335) |
| Fault reset | write 1 to 40301 | write the event's **SPN / FMI to Reset Event (1048)**, once the condition has gone; **Acknowledge All Events (304)** silences the horn |
| Security | none | five levels; **SCADA access drops after 30 s idle**; by default no passwords, so level 2 is granted (section 4.4) |
| Exception codes | gateway codes (02 address, 03 count, 0B no response) | the EMCP's own: **read FC 3: 01 address invalid, 02 count, 03 not readable**; write: 02 address, 03 value, 04 not writable |
| Unavailable data | 65535 in the block | data outside its range (0xFFFF for 1-register points) when the source isn't present (section 6.3) |

## 2. Model

**Cat G3512 natural gas, 1,000 ekW, 480 V, EMCP 4.4** *(A: the gen-set
model; the guide covers the control only)*.
- The same CSV ratings as the Cummins rows (`kw_rating`, `volts`).
- The shared engine core gives rpm, coolant, oil, battery, frequency,
  voltage and kW.
- The Cat file adds its own start sequence and its event numbering.

**Start / stop sequence** (EMCP 4 operation manual not provided, *A*:
EMCP 4 setpoint defaults):
- **Start delay:** 0 s.
- **Crank:** 10 s per cycle, 10 s rest, 3 cycles, then **overcrank**.
- **Cooldown:** 5 min (`Bypass Cooldown (300)` skips it).
- **Emergency stop:** stops at once, no cooldown.
- **ECS RUN:** starts and runs regardless of Remote Initiate.
- **ECS STOP:** stops after cooldown, and is required to reset shutdowns
  *(A)*.

## 3. Integration (Appendix A)

**Holding registers** as the guide numbers them. The simulator serves them
at 40000 + address (PDU addressing).

**Read:**

| Group | Registers |
|---|---|
| AC | 100 VL-L avg, 101 I avg, 102 Hz, 103 / 104 PF and lagging, 105 % kW, 106 total kW (32-bit), 108-116 phase V / I, 138 kVA, 141 kVAr, 144 kWh (32-bit), 148 VL-N avg |
| Engine | 199 oil temp, 200 oil pressure, 201 coolant temp, 202 battery V, 203 rpm, 204 operating hours (32-bit, 0.05 h) |
| State | 206 auto start/stop state, 301 ECS position, 307 auto start/stop fuel control |
| Counters | 213 crank attempts, 215 successful starts (32-bit) |
| Events | 334 event count, 335 lamp status, 342-356 alarm groups, 1500-2059 event log (40 × 14 registers) |
| Status | 612 E-stop input, 1054 cooldown remaining |
| Breaker / bus | 1065 breaker status (0 open, 1 closed, 2 locked out), 1067 / 1068 frequency / voltage within limits, 1070 bus live, 1111 dead bus arbitration state, 1120 load demand state |
| Load shed | 1129 load shed command active |
| System | 1090 control online, 1142 / 1143 SCADA link status |
| Security | 732 current security level |

**Written:**
- 300 Bypass Cooldown;
- 302 ECS Command;
- 304 Acknowledge All;
- 700 Write Access Password;
- 733 Set Security Level;
- 1048 Reset Event (32-bit SPN / FMI);
- 1055 Remote Initiate;
- 1056 Emergency Stop;
- 1130 Load Shed Reset.

**Alarm Group 3** (fixed by the guide):

| Column 1, shutdowns | Column 2, warnings |
|---|---|
| bit 0 E-stop, 1 overcrank, 2 high coolant temp, 4 low oil pressure, 5 overspeed, 7 low gas pressure, 9 high battery voltage | 14 engine running, 13 EPS supplying load, 12 charger AC failure, 11 low cranking voltage, 10 low battery voltage, 8 ECS not in Auto, 7 low gas pressure, 4 low oil pressure, 2 high coolant temp |

Alarm Groups 1 / 2 are configured in Cat ET for the RS-485 annunciators.
They read 0 here *(A)*.

## 4. Events (SPN / FMI)

The DTC list wasn't provided. These are the standard J1939 SPNs, with
Cat's usual FMIs *(A where marked)*:

| Instructor fault / plant event | SPN / FMI | Type |
|---|---|---|
| `low_oil` | 100 / 17 warning, 100 / 1 shutdown | standard J1939 |
| `high_coolant` | 110 / 15 warning, 110 / 0 shutdown | standard J1939 |
| `overspeed` | 190 / 0 shutdown | standard J1939 |
| `fail_to_start`, `fail_to_crank` | 1664 / 31 Overcrank *(A)* | shutdown |
| `low_battery` / `weak_battery` | 168 / 18 low battery warning; 168 / 17 low cranking voltage *(A)* | warning |
| `charger_fail` | Battery Charger AC Failure, 2436-range custom event *(A: code)* | warning |
| `low_gas` | Low Gas Pressure (alarm group 3 bit 7) *(A: SPN 1390)* | warning / shutdown |
| `high_ac_volts` / `low_ac_volts` | 2448 / 0, 2448 / 1 generator voltage *(A)* | shutdown |
| `high_current` | 2448-range overcurrent *(A)* | shutdown |
| `overload` (plant event) | generator real power high *(A)* | warning |
| `underfrequency` (plant event) | 2436 / 1 generator frequency low *(A)* | shutdown |
| `cb_fail_to_close` / `fail_to_sync` (plant events) | breaker failure to close / sync timeout *(A)* | warning |
| E-stop (1056 or the input) | 970 / 31 Emergency Stop *(A)* | shutdown |
| `comm_loss` | the device stops answering (TCP connection refused / timeout) | — |

**Each event appears in the log** with status Active / Present / Inactive,
an occurrence count and hourmeters, as section 5.7 defines.

**Reset:**
- Write the event's SPN / FMI to 1048 after its cause has gone, with the ECS
  in STOP *(A)*.
- The display Reset key on the web page does the same for all events.

## 5. Plant

**Station 1 *(question 1)*:**
- *Default:* station 1 stays **Cummins**. Paralleled sets of mixed make are
  rare, and the design note said so.
- A ready schedule `configs/gen_plant/generators_cat.csv` (four Cat sets,
  unit IDs 1-4) switches the whole plant with one line in `station-1.yaml`.
- The Cat file is also usable row by row.

**Paralleling:**
- The EMCP 4.4 has dead bus arbitration, synchronizing, load sharing and
  load sense load demand.
- The plant's existing paralleling logic stays in charge. Each Cat set
  reports the plant's state through its own registers: breaker status
  (1065), bus live (1070), dead bus arbitration state (1111), load demand
  state (1120).
- The DMC 1500 style master unit (unit 5) stays as the site's paralleling
  switchgear *(question 3)*.

**Load shed:**
- The plant's shed signal sets Load Shed Command Active (1129) on every Cat
  set.
- 1130 resets it.

**Comm settings:**
- *Default:* served on the generator plant's Modbus TCP port, one unit ID
  per set *(A: a real EMCP 4.4 has its own IP address; unit ID = its slave
  address)*.
- The Cat unit uses the EMCP's limits and exception codes (section 1) in
  place of the gateway's.

## 6. Demo logic, page, tests

**Demo logic:**
- Reads the run state by role. The Cat `decode()` reads 206, `RUNNING`.
- The Modbus demo reads use the vendor's register numbers, which it already
  does through `role_register`.

**Web page:**
- Panel keys: **Stop / Auto / Run** (the ECS), **Reset** (all inactive
  latched events), **Acknowledge**.
- Vendor fields:
  - ECS position;
  - start/stop state;
  - lamp;
  - active SPN / FMIs.

**Tests:**
- The genset conformance tests pass for `cat_emcp44`.
- Cat tests:
  - scaling and offsets, including 32-bit kW with its offset;
  - ECS command and Remote Initiate;
  - E-stop command;
  - crank cycles and overcrank;
  - cooldown and bypass;
  - the event log format, read back and decoded;
  - Reset Event by SPN / FMI (with the cause still present: refused);
  - Alarm Group 3 bits;
  - security level and the 30 s SCADA timeout;
  - the 125-register read limit and the EMCP exception codes;
  - load shed 1129 / 1130.

**Golden traces:** none change, because station 1 and the default layout
stay Cummins.

**Docs:**
- `docs/GENSET_CAT_EMCP4.md`;
- README vendor table;
- a `GENERATOR_DESIGN.md` pointer.

## 7. Questions for review (proposed defaults)

1. **Where it's used.** *Default:* station 1 stays Cummins. Add a
   `generators_cat.csv` to switch the whole plant to Cat with one line.
2. **Engine and setpoints.** *Default (A):* G3512 1,000 ekW; crank 10 s, rest
   10 s, 3 cycles; cooldown 5 min.
3. **Paralleling.** *Default:* the plant's paralleling and the DMC-style
   master unit stay. The Cat sets report breaker, bus and load demand state
   in their own registers.
4. **SPN / FMI.** *Default:* standard J1939 SPNs where they exist, *(A)* for
   generator-protection codes until the EMCP 4 DTC list is available.
5. **Fault reset rules.** *Default (A):* Reset Event needs the cause gone and
   the ECS in STOP.
6. **Security.** *Default:* no passwords (manual default, level 2). A setting
   `scada_password` turns on password entry (700) and the 30 s SCADA access
   timeout, for training.
7. **Modbus behaviour.** *Default:* the EMCP's own limits and exception codes
   (125 registers, read exception 01 for a bad address), not the Cummins
   gateway's.

**Build order with the AERCO design** ([AERCO_BMK_DESIGN.md](AERCO_BMK_DESIGN.md),
also awaiting review): the AERCO first, then the Cat.
