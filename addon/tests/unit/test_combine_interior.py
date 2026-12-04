# SPDX-License-Identifier: GPL-3.0-or-later
"""Combine interior layers: the heights offered for a nozzle and layer height, and what the engine makes of a value."""
from __future__ import annotations

import pytest

from slicewright.core import combine_interior as ci


def test_a_04_nozzle_with_02_layers_offers_two_layers_only():
    (only,) = ci.heights(0.4, 0.2)
    assert (only.layers, only.mm, only.share, only.comfortable) == (2, 0.4, 1.0, False)


def test_fine_layers_offer_more_heights_up_to_the_nozzle():
    found = ci.heights(0.4, 0.08)
    assert [h.layers for h in found] == [2, 3, 4, 5]
    assert [h.mm for h in found] == [0.16, 0.24, 0.32, 0.4]
    assert [h.comfortable for h in found] == [True, True, False, False]


def test_a_bigger_nozzle_allows_thicker_layers_capped_at_eight():
    assert [h.mm for h in ci.heights(0.6, 0.2)] == [0.4, 0.6]
    assert len(ci.heights(1.0, 0.05)) == 7 and ci.heights(1.0, 0.05)[-1].layers == ci.MAX_LAYERS


@pytest.mark.parametrize("nozzle, layer", [(0.4, 0.28), (0.2, 0.12), (0.0, 0.2), (0.4, 0.0)])
def test_nothing_fits(nozzle, layer):
    assert ci.heights(nozzle, layer) == []


def test_chosen_rounds_down_to_whole_layers_and_zero_means_two():
    assert ci.chosen(0.0, 0.4, 0.12).mm == pytest.approx(0.24)
    assert ci.chosen(0.4, 0.4, 0.12).layers == 3
    assert ci.chosen(0.3, 0.4, 0.2) is None
    assert ci.chosen(0.5, 0.4, 0.2) is None


def test_status_lines():
    text, problem = ci.status(0.0, 0.4, 0.12)
    assert text.startswith("Two layers (automatic): 0.24 mm") and not problem
    text, problem = ci.status(0.4, 0.4, 0.2)
    assert "at the nozzle's limit" in text and problem
    assert ci.status(0.6, 0.4, 0.2) == ("Taller than the 0.4 mm nozzle: the slice will be refused.", True)
    assert "nothing is combined" in ci.status(0.3, 0.4, 0.2)[0]
    assert "nothing is combined" in ci.status(0.0, 0.4, 0.28)[0]
