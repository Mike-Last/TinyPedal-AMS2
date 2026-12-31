#  TinyPedal is an open-source overlay application for racing simulation.
#  Copyright (C) 2022-2026 TinyPedal developers, see contributors.md file
#
#  This file is part of TinyPedal.
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
Tyre & brake heatmap from optimal temperature range (fork)
"""

from __future__ import annotations

from .. import cfg
from ..setting.default_brakes import BRAKEINFO_DEFAULT, BRAKES_DEFAULT
from ..setting.default_compounds import COMPOUNDINFO_DEFAULT, COMPOUNDS_DEFAULT


def is_default_tyre_heatmap(compound_name: str) -> bool:
    """Is compound without a heatmap that the user has selected"""
    compound = cfg.user.compounds.get(compound_name)
    if compound is None:
        return True
    default = COMPOUNDS_DEFAULT.get(compound_name, COMPOUNDINFO_DEFAULT)
    return compound.get("heatmap") == default["heatmap"]


def is_default_brake_heatmap(brake_name: str) -> bool:
    """Is brake without a heatmap that the user has selected"""
    brake = cfg.user.brakes.get(brake_name)
    if brake is None:
        return True
    default = BRAKES_DEFAULT.get(brake_name, BRAKEINFO_DEFAULT)
    return brake.get("heatmap") == default["heatmap"]


def range_heatmap_color(
    lowest: float, highest: float, step: float, swap_style: bool = False,
    fg_color: str = "", bg_color: str = "") -> tuple[tuple[float, tuple[str, str]], ...]:
    """Heatmap color of a temperature range, same output format as load_heatmap_color

    Green from lowest to highest (whole degrees), blue to cyan below, yellow to red above.

    Args:
        step: degrees between colors outside of the range.
    """
    heatmap = (
        (-273.0, "#44F"),
        (lowest - 2.0 * step, "#48F"),
        (lowest - step, "#4FF"),
        (lowest + 0.0, "#4F4"),
        (highest + 1.0, "#FF4"),
        (highest + step, "#F84"),
        (highest + 2.0 * step, "#F44"),
    )
    if swap_style:
        return tuple((temp, (fg_color, color)) for temp, color in heatmap)
    return tuple((temp, (color, bg_color)) for temp, color in heatmap)
