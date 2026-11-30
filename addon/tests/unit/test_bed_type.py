# SPDX-License-Identifier: GPL-3.0-or-later
from slicewright.core import bed_type


def test_the_default_is_the_textured_pei_plate():
    assert bed_type.engine_value(bed_type.DEFAULT) == "Textured PEI Plate"


def test_a_chosen_plate_gives_its_engine_value_and_an_unknown_one_the_default():
    assert bed_type.engine_value("COOL") == "Cool Plate"
    assert bed_type.engine_value("nonsense") == "Textured PEI Plate"
    assert len({plate_id for plate_id, _, _ in bed_type.PLATES}) == len(bed_type.PLATES) == 6
