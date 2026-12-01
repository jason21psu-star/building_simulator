# Change orders

Every point between the simulators and the controllers lives in YAML. A
change order is a YAML edit followed by a restart of the simulator host.

- **Change every unit of a type:** edit the template, `configs/templates/hw_unit_heater.yaml`.
- **Change one unit:** add the change to that instance in the host config, `configs/station-1.yaml`.

Available signals and inputs are listed at the bottom of each template.

**Object names in the ALC controllers end in `_1`.** A value the simulator
writes into an ALC controller (`controller.writes`) is found by its object
name, and that name always ends in `_1` (`hw_supply_temp_1`). Spell the full
name in `object_name`; the simulator adds `_1` to any name that doesn't end in
it. Each unit heater has its own controller, so every unit heater uses the same
names (`fan_amps_1`, `zone_temp_1`).

---

## CO-1: Add a HW supply temperature sensor (all unit heaters)

*Owner wants to trend the HW supply pipe temperature at every unit heater.*

Field work for the trainee: in each unit heater's controller, create an input
named `hw_supply_temp_1` and set it Out_Of_Service.

Template change, under `controller.writes`:

```yaml
    - name: HW supply temp
      signal: pipe_temp
      object_name: "hw_supply_temp_1"
      demo_object: "analog-input,{n}0"   # only used by --demo
      deadband: 0.5
      heartbeat: 30
```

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
  - name: UH-2-SIM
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
      object_name: "aquastat_1"
      demo_object: "binary-input,{n}"
      heartbeat: 30
```

Binary signals are written as active/inactive. The deadband is ignored.

---

## CO-4: Add another unit heater (UH-3)

Add an instance to the host config with a new device instance, MAC and `n`:

```yaml
  - name: UH-3-SIM
    template: templates/hw_unit_heater.yaml
    device_instance: 4010003
    mac: 3
    vars: { n: 3 }                    # demo object IDs only
    controller:
      device_instance: 240106         # UH-3's own controller: fan_amps_1, zone_temp_1
```

It appears in WebCTRL as device 4010003 at address 5001:3 behind the
simulator router.

---

## CO-5: Rename or remove a point

- **Rename:** if the trainee's program uses a different object name, change
  `object_name`. Names can also differ per instance by overriding
  `controller.writes` on that instance.
- **Remove:** delete the entry or comment it out.

---

## Web page tabs: order, grouping, overview values

Nothing here changes a BACnet object; restart the host to apply.

- **Order of the tabs:** edit the categories in `configs/navigation.yaml`
  (or name another file with `web: { navigation: <file> }` in the host
  config). Within a category, units follow the host config file order.
- **Move or pin a unit:** list it under a category's `units`, for example
  `- { name: Air, types: [ahu_vav_econ, ahu, doas], units: [UH-1-SIM] }`.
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

The model name is what the ALC system shows when it discovers a device
(display name = model name + device instance - MAC). Restart the host to
apply, then rediscover the device in ALC.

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
`--controller UH-1-SIM=240115`, or use the web page's *Controller link*
panel. Object names stay the same, and the simulator scans the new
controller's object list.
