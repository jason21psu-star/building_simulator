# Caterpillar EMCP 4.4 generator set simulator

A Caterpillar G3512 natural gas generator set with the EMCP 4.4 control, on
the EMCP's native Modbus TCP port, behind the genset interface
(`hvacsim/models/components/gensets/cat_emcp44.py`). The design is in
[CAT_EMCP4_DESIGN.md](CAT_EMCP4_DESIGN.md).

**Source document:** Caterpillar *EMCP 4 SCADA Data Links, Application and
Installation Guide* (©2010): section 4 (addressing, function codes, data
interpretation, security), section 5 (data points, start / stop control,
events), section 6 (exception responses, invalid data), Appendix A (register
data).

Not provided: the EMCP 4 operation manual (start, crank and cooldown
setpoints) and the Diagnostic Trouble Code list. Values from those are marked
*(A)*.

## Choosing it

| Model (CSV `model` column) | Integration |
|---|---|
| `cat_emcp44` | Modbus TCP, the EMCP's own port: function codes 3 / 6 / 16, up to 125 registers per read |

**Station 1** stays Cummins. To switch the whole generator plant to Cat, point
`station-1.yaml` at the ready schedule:

```yaml
      generators: gen_plant/generators_cat.csv
```

Rows can also be mixed one by one (the `model` column). Each set is served on
the generator plant's Modbus port (502) at its `unit_id` *(A: a real EMCP 4.4
has its own IP address; the unit ID stands for its slave address)*. The
paralleling master stays at unit 5.

**Settings** (CSV columns, or the plant's `genset: {cat_emcp44: {...}}`):

| Setting | Default | Meaning |
|---|---|---|
| `scada_password` | none | up to 8 digits: turns on password entry (700) and the 30 s SCADA access timeout |
| `crank_s`, `rest_s`, `crank_cycles` | 10 s, 10 s, 3 *(A)* | crank cycle, rest, cycles before overcrank |
| `cooldown_s` | 300 s *(A)* | cooldown after a stop |

## Addressing (section 4.1)

The guide numbers holding registers in decimal **from 1**, e.g. Engine rpm
(203). With **PDU addressing** add 40,000: the simulator serves Engine rpm at
**40203**. On the wire the address is one less (203 → 0x00CA). A client that
numbers registers 4xxxx (the BAS's Modbus driver, the demo logic) reads
40203.

## What it serves (Appendix A)

| Group | Registers (guide address) | Scaling |
|---|---|---|
| AC | 100 V L-L avg, 101 I avg, 102 Hz, 103 PF, 104 PF lagging, 105 % kW, 106-107 total W, 108-116 phase V / I, 138 VA, 141 VAr, 144 kWh, 148 V L-N avg | V and A 1 /bit; Hz 1/128; PF 1/16384, offset −1.0; % 0.0078125, offset −251 %; **W / VA / VAr 32-bit, 1 /bit, offset −2,000,000,000** |
| Engine | 199 oil temp, 200 oil pressure, 201 coolant temp, 202 battery V, 203 rpm, 204-205 operating hours | °C 0.03125, offset −273; kPa 0.125; V 0.05; rpm 0.125; hours 0.05 (32-bit) |
| State | 206 Automatic Start/Stop State, 301 ECS position, 307 fuel control enabled, 1054 cooldown remaining (s) | 206: 0 INIT … 3 RUNNING, 5 COOLDOWN, 6 STOPPING, 7 STOPPED |
| Counters | 213-214 crank attempts, 215-216 successful starts | 32-bit |
| Events | 334 event count, 335 lamp (1 red, 4 amber, 5 both), 342-356 alarm groups, 1500-2059 event log (40 × 14) | section 5.7 |
| Breaker / bus | 1065 breaker (0 open, 1 closed, 2 locked out), 1067 / 1068 frequency / voltage within limits, 1069 bus voltage within limits, 1070 bus live, 1111 dead bus arbitration state, 1120 load sense load demand state | |
| Other | 612 / 613 E-stop and initiate inputs, 732 security level, 1090 control online, 1129 load shed active, 1142 / 1143 SCADA link status | |

Addresses inside 100-148 and 198-216 that the guide lists but the model does
not compute read **0xFFFF**, "outside its data range" (section 6.3).

**Written:**
- 300 Bypass Cooldown (1);
- **302 Engine Control Switch Command** (0 STOP, 1 AUTO, 2 RUN);
- 304 Acknowledge All Events;
- 310 Key Press;
- 700-707 Write Access Password (16 ASCII digits, padded with spaces);
- 733 Set Security Level;
- **1048-1049 Reset Event** (the event's SPN / FMI, 32-bit, security level 1);
- **1055 Remote Initiate Command**;
- **1056 Emergency Stop Command**;
- 1130 Load Shed Command Reset.

## Start and stop (section 5.5)

| Command | Behaviour |
|---|---|
| ECS AUTO + Remote Initiate (1055) = 1, or the plant's group start | start; 0 (and no group start) stops after cooldown |
| ECS RUN | starts and runs whatever the initiate |
| ECS STOP | stops after cooldown; needed to reset shutdowns *(A)* |
| Emergency Stop (1056) = 1 | stops at once, breaker open, no cooldown; event 970-31 |
| Bypass Cooldown (300) = 1 | ends a cooldown now |

**Sequence** *(A: timings)*: INIT 2 s at power-up → PRE_CRANK → STARTING
(crank 10 s, rest 10 s, 3 cycles, gas fires after 3 s, 6 s to rated) →
RUNNING → PRE_COOLDOWN (breaker opens) → COOLDOWN 5 min → STOPPING →
STOPPED.

## Events (section 5.7)

**Each event** has an entry in the event log, with its SPN / FMI, status
(**Active**: condition present; **Present**: condition gone, latched;
**Inactive**: reset), occurrence count and first / last hourmeters and time
stamps. The log lists the newest event first *(A)*; unused entries read
0xFFFF.

**Entry layout** (14 registers, lowest address first; the guide numbers them
13 down to 0, most significant word first *(A: the order)*):

| Offset | Content |
|---|---|
| 0 | log entry index |
| 1-2 | SPN / FMI: bits 23:5 SPN, bits 4:0 FMI |
| 3 | bits 11:8 status (0000 Inactive, 0100 Active, 0101 Present), bits 7:0 count |
| 4-5 / 6-7 | first / last hourmeter, 0.05 h/bit |
| 8-10 / 11-13 | first / last time stamp (year −1985, day, month, hour, minute, ¼ s) |

**Shutdowns latch** (Active → Present). **Warnings clear themselves** when
their condition goes *(A)*.

**Reset:**
- Write the event's SPN / FMI to **Reset Event (1048)**, with FC 16 (it is
  two registers). It needs security level 1.
- It works only once the condition has gone and with the **ECS in STOP**
  *(A)*. Otherwise the write is accepted and the event stays.
- The web page's Reset key resets every event whose condition has gone (ECS
  in STOP).
- **Acknowledge All (304)** silences the horn bits; the events stay.

**SPN / FMI used** (standard J1939 SPNs; *(A)* where the DTC list would
decide):

| Instructor fault / plant event | SPN-FMI | Type | Alarm Group 3 |
|---|---|---|---|
| E-stop (1056) | 970-31 *(A)* | shutdown | col 1 bit 0 |
| `fail_to_start`, `fail_to_crank` | 1664-31 overcrank *(A)* | shutdown | col 1 bit 1 |
| `high_coolant` | 110-15 / 110-0 | warning / shutdown | col 2 bit 2 / col 1 bit 2 |
| `low_oil` | 100-17 / 100-1 | warning / shutdown | col 2 bit 4 / col 1 bit 4 |
| `overspeed` | 190-0 | shutdown | col 1 bit 5 |
| `low_gas` | 1390-17 running / 1390-1 on a start *(A: SPN)* | warning / shutdown | col 2 bit 7 / col 1 bit 7 |
| `low_battery` | 168-18 | warning | col 2 bit 10 |
| `weak_battery` | 168-17 low cranking voltage *(A: FMI)* | warning | col 2 bit 11 |
| `charger_fail` | 520192-31 *(A: proprietary SPN)* | warning | col 2 bit 12 |
| `high_ac_volts` / `low_ac_volts` | 2440-0 / 2440-1 *(A)* | shutdown | |
| `high_current` | 2448-0 *(A)* | shutdown | |
| `overload` (plant) | 2452-15 *(A)* | warning | |
| `underfrequency` (plant) | 2436-1 *(A)* | shutdown | |
| `cb_fail_to_close` (plant) | 3545-7 *(A)* | warning | |
| `fail_to_sync` (plant) | 520193-31 *(A: proprietary SPN)* | warning | |
| `comm_loss` | the EMCP stops answering (no response at all) | | |

**Alarm Group 3** (350 column 1, 351 column 2, 352 horn) also carries 351
bit 14 engine running, bit 13 EPS supplying load, bit 8 ECS not in Auto.
Alarm Groups 1, 2 and 4 are configured in Cat ET for annunciators and read 0
*(A)*.

## Security (section 4.4)

- **Default:** no passwords, so level 2 is granted at power-up (732 = 2).
- **`scada_password` set:** the link starts at **No Access** (732 = 0xFFFF).
  Reads answer exception 03 and writes exception 04 *(A: which codes)*.
- Write the password to Write Access Password (700, 8 registers of ASCII
  digits padded with 0x20) → level 2 (no Level 1 / 2 passwords configured).
  A wrong password changes nothing; other characters give exception 03.
- **30 s without a request** on the link drops access back to No Access.
- Set Security Level (733) drops to a lower level; Reset Event then needs
  level 1 (exception 04).

## Modbus behaviour (sections 4.2 and 6.2)

The EMCP answers with its own exception codes, not a gateway's:

| Request | Exception |
|---|---|
| FC 3, start or end address not defined | 01 |
| FC 3, count < 1 or > 125 | 02 |
| FC 3, a Write register in the span | 03 |
| FC 6 / 16, address not defined | 02 |
| FC 6 / 16, value out of range (e.g. ECS 7), FC 16 count > 123 or byte count wrong, half of a two-register value | 03 |
| FC 6 / 16, a Read register in the span; security level too low | 04 |
| any other function code (1, 2, 4, 5, 15 …) | 01 |
| device offline (`comm_loss`) | **no response**: the client times out |

## Paralleling and load shed

The plant's paralleling logic stays in charge (dead bus closure, synchronizing,
load sharing, load demand), with the DMC 1500 style master at unit 5. Each Cat
set reports it in its own registers: breaker (1065), bus live (1070), dead bus
arbitration state (1111: 13 BRKR CLOSED, 12 LIVE BUS, 5 CLOSE GRANTED, 1 DBA
ENABLED), load demand state (1120: 2 ANALYZING KW on the bus, 7 LSLD STANDBY
when stopped by load demand).

**Load shed:** when the master sheds, every Cat set shows Load Shed Command
Active (1129 = 1). It stays latched until Load Shed Command Reset (1130) is
written with the master no longer shedding.

## Web page

The generator plant page shows the set with its own heading and status line,
its vendor fields (ECS, start/stop state, lamp, active SPN-FMIs, rpm, coolant,
oil, battery, SCADA access / load shed) and panel keys **Stop / Auto / Run**
(the ECS), **Reset** and **Acknowledge**.

## Not modelled

Engine speed and voltage biasing (1057-1062), utility monitoring, fuel
transfer, the legacy log (1033 / 1034), Event Log Module Selection (other
modules' logs), Level 3 passwords and the 10 minute level timeout, idle
operation. Nothing has been tested against a real EMCP 4.4.
