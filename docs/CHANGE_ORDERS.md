# Change orders

Every point between the simulators and the controllers lives in YAML. A
change order is a YAML edit followed by a restart of the simulator host.

- **Change every unit of a type:** edit the template, `configs/templates/hw_unit_heater.yaml`.
- **Change one unit:** add the change to that instance in the host config, `configs/station-1.yaml`.

Available signals and inputs are listed at the bottom of each template.

**Object names in the BAS controllers are set in `configs/bas_points.csv`**
(see CO-6). A template's `object_name` is the point's **base name**
(`hw_supply_temp`), with no vendor convention. After adding a point, refresh
the BAS points file and set the name the BAS uses there; station 1's names
end in `_1` (`hw_supply_temp_1`). Each unit heater has its own controller, so
every unit heater uses the same names.

---

## CO-1: Add a HW supply temperature sensor (all unit heaters)

*Owner wants to trend the HW supply pipe temperature at every unit heater.*

Field work for the trainee: in each unit heater's controller, create an input
named `hw_supply_temp_1` and set it Out_Of_Service.

Template change, under `controller.writes`:

```yaml
    - name: HW supply temp
      signal: pipe_temp
      object_name: "hw_supply_temp"      # base name
      demo_object: "analog-input,{n}0"   # only used by --demo
      deadband: 0.5
      heartbeat: 30
```

Then refresh the BAS points file (CO-6) and set `object_name` to
`hw_supply_temp_1` on the new `UH-1,pipe_temp` and `UH-2,pipe_temp` rows.

---

## CO-2: Add a fan start/stop relay on UH-2 only

*Owner wants the controller to be able to stop UH-2's fan (unoccupied
lockout), with the aquastat still in series as a safety.*

Field work for the trainee: add a network output in the logic that writes
the simulator's new **BO-2** on device 4010002.

Instance change in the host config. A `commands` list on an instance
replaces the template's list, so repeat BO-1 (or use `add_commands`, which
appends to the template's list; `add_monitor` and `controller.add_writes`
work the same way):

```yaml
  - name: UH-2
    template: templates/hw_unit_heater.yaml
    device_instance: 4010002
    mac: 2
    vars: { n: 2 }
    controller:
      device_instance: 240105
    equipment:
      params:
        fan_control: controller_and_aquastat   # motor needs BOTH the BO and the aquastat
    commands:
      - { object: "binary-output,1", name: HWV_CMD, input: valve_cmd, active_text: Open, inactive_text: Closed }
      - { object: "binary-output,2", name: FAN_CMD, input: fan_cmd,   active_text: Start, inactive_text: Stop }
```

Training point: the controller can now command the fan on, but it still
won't run until the aquastat makes.

---

## CO-3: Monitor the aquastat contact

*Owner wants an alarm when the aquastat is open during a call for heat.*

Field work for the trainee: create a BI named `aquastat_1` (Out_Of_Service).

```yaml
    - name: Aquastat status
      signal: aquastat_closed
      object_name: "aquastat"            # base name
      demo_object: "binary-input,{n}"
      heartbeat: 30
```

Then refresh the BAS points file (CO-6) and name the new rows `aquastat_1`.

Binary signals are written as active/inactive. The deadband is ignored.

---

## CO-4: Add another unit heater (UH-3)

Add an instance to the host config with a new device instance, MAC and `n`:

```yaml
  - name: UH-3
    template: templates/hw_unit_heater.yaml
    device_instance: 4010003
    mac: 3
    vars: { n: 3 }                    # demo object IDs only
    controller:
      device_instance: 240106         # UH-3's own controller
```

It appears in the BAS as device 4010003 at address 5001:3 behind the
simulator router. Refresh the BAS points file (CO-6): the new `UH-3` rows
come in as `fan_amps` and `zone_temp`; set them to `fan_amps_1` and
`zone_temp_1`.

---

## CO-5: Rename or remove a point

- **Rename:** if the trainee's program uses a different object name, change
  that point's `object_name` in `configs/bas_points.csv` (CO-6).
- **Remove:** delete the entry from the template or instance, or comment it
  out, then refresh the BAS points file (CO-6), which drops the row.

---

## CO-6: Rename the BAS points (another BAS, or another naming standard)

`configs/bas_points.csv` lists every point the simulator writes into the BAS,
one row each, with the object name it looks for. Open it in a spreadsheet,
edit the `object_name` column, save as CSV, and restart the host.

| Column | |
|---|---|
| `unit`, `signal` | Which point. Don't edit. |
| `object_name` | The BACnet object name in the BAS controller. |
| `object` | Optional fixed object ID instead of a name, e.g. `analog-input,7`. |
| `description` | Free text. |

- **Refresh after any equipment change** (new unit, new point, removed
  point). Names already set are kept, new points come in with their base
  name, and rows for points that no longer exist are dropped and listed:

  ```bash
  python -m hvacsim configs/station-1.yaml --export-bas-points configs/bas_points.csv
  ```

- **For a BAS without the `_1` convention:** set the names it uses, or
  remove `bas_points:` from the host YAML to use the base names
  (`ma_temp`, `fan_amps`).
- The controller each point is written to is **not** set here. It stays in
  the YAML, `vav_schedule.csv` and the plant CSVs.
- On startup, a point with no row uses its base name, and the unit page tags
  it "not in points file". A row naming a signal its unit doesn't have stops
  the host with the row number.

---

## Web page tabs: order, grouping, overview values

Nothing here changes a BACnet object; restart the host to apply.

- **Order of the tabs:** edit the categories in `configs/navigation.yaml`
  (or name another file with `web: { navigation: <file> }` in the host
  config). Within a category, units follow the host config file order.
- **Move or pin a unit:** list it under a category's `units`, for example
  `- { name: Air, types: [ahu_vav_econ, ahu, doas], units: [UH-1] }`.
- **Put a unit in another unit's tab:** `system: AHU-1` on the instance (for
  example the bench drives next to AHU-1). `system: Lab bench` (not a unit
  name) makes a shared tab of that name.
- **Overview values for one unit:** `overview:` on the instance replaces
  its type's key values:
  `overview: [ { signal: zone_temp_actual, label: zone, units: "°F", digits: 1 } ]`.
  For an on/off signal, `units: "occupied|unoccupied"` gives the text for
  each state.

---

## BACnet model names of the simulated devices

The model name is what the BAS shows when it discovers a device
(display name = model name + device instance - MAC). Restart the host to
apply, then rediscover the device in BAS.

- **A unit** (unit heater, drive, AHU, DOAS, VAV, weather station, a plant's
  main device): `model_name:` near the top of its template in
  `configs/templates/`, or `model_name:` on one instance in the host config.
- **Plant I/O devices** (the "field wiring" devices of CHP-1, HWP-1 and
  GEN-PLANT-1): `plant.io_model_name` in the plant template
  (`chw_plant.yaml`, `hw_plant.yaml`, `gen_plant.yaml`), or in the
  instance's `plant:` section in the host config for one plant. One device:
  `model_name` on its `io_devices` entry,
  `241002: { device_instance: 4010042, mac: 42, model_name: Secondary pump I/O }`.
- **Chillers** keep their vendor's name (`DEVICE_MODEL_NAME` in the chiller's
  code); boilers show their model's display name with " (simulated)".

---

## Re-addressing a controller

The trainee picks each controller's device ID. Change
`controller.device_instance` on the instance, pass
`--controller UH-1=240115`, or use the web page's *Controller link*
panel. Object names stay the same, and the simulator scans the new
controller's object list.
