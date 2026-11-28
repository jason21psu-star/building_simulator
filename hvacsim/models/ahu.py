"""
AHU-1 (equipment type ahu_vav_econ): the VAV AHU with economizer, 4-fan supply array and
return fan, now built from sections (models/air_unit.py, docs/AHU_SECTIONS_DESIGN.md).
Its physical design is docs/AHU_DESIGN.md.
"""

from .air_unit import AhuVavEcon as Ahu, AirUnit, Doas  # noqa: F401
