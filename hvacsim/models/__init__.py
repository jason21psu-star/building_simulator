"""Equipment model registry.  Add new equipment types here."""

from .ahu import Ahu, AirUnit, Doas
from .chw_plant import ChwPlant
from .gen_plant import GenPlant
from .hw_plant import HwPlant
from .base import EquipmentModel, FaultDef, SignalDef
from .unit_heater import HotWaterUnitHeater
from .vav import VavReheat
from .vfd_fan import VfdFan
from .weather_station import WeatherStation

MODELS = {
    HotWaterUnitHeater.TYPE: HotWaterUnitHeater,
    VfdFan.TYPE: VfdFan,
    WeatherStation.TYPE: WeatherStation,
    Ahu.TYPE: Ahu,
    AirUnit.TYPE: AirUnit,
    Doas.TYPE: Doas,
    VavReheat.TYPE: VavReheat,
    ChwPlant.TYPE: ChwPlant,
    HwPlant.TYPE: HwPlant,
    GenPlant.TYPE: GenPlant,
}

__all__ = ["EquipmentModel", "FaultDef", "SignalDef", "MODELS"]
