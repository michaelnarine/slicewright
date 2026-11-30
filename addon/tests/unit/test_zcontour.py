# SPDX-License-Identifier: GPL-3.0-or-later
"""The pre-slice checks of the Z contouring settings (``core/zcontour.py``)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from slicewright.core import zcontour as z


def obj(name="Part", **overrides):
    return SimpleNamespace(name=name, config_overrides=overrides)


def plate(**values):
    return {"layer_height": "0.2", "zaa_enabled": "1", "zaa_min_z": "0.05", **values}


def test_nothing_to_say_when_off_or_well_set():
    assert z.check(plate(zaa_enabled="0", zaa_min_z="9"), [obj()]) == []
    assert z.check({"layer_height": "0.2"}, [obj()]) == []                     # an engine without the keys
    assert z.check(plate(), [obj()]) == []
    assert z.check(plate(zaa_min_z="0"), [obj()]) == []
    assert z.check(plate(), []) == []


@pytest.mark.parametrize("min_z", ["0.25", "-0.01"])
def test_a_value_outside_the_layer_is_an_error_naming_the_setting(min_z):
    (issue,) = z.check(plate(zaa_min_z=min_z), [obj("A"), obj("B")])           # the plate's own value: one row
    assert (issue["level"], issue["code"], issue["opt_key"], issue["object_name"]) == ("error", z.REFUSED, z.KEY, None)
    assert "0.2 mm" in issue["message"] and "0.05 mm suits" in issue["message"]


def test_the_layer_height_itself_is_accepted_but_weak():
    (issue,) = z.check(plate(zaa_min_z="0.2"), [obj()])
    assert (issue["level"], issue["code"]) == ("warning", z.WEAK)


def test_a_value_large_for_fine_layers_warns_with_a_suggestion():
    (issue,) = z.check(plate(layer_height="0.08"), [obj()])
    assert issue["level"] == "warning" and "Try 0.02 mm" in issue["message"]
    assert z.check(plate(layer_height="0.16"), [obj()]) == []


def test_an_objects_overrides_are_checked_and_named():
    found = z.check(plate(zaa_enabled="0"), [obj("Fine", zaa_enabled="1", layer_height="0.08"), obj("Other")])
    assert [(i["code"], i["object_name"]) for i in found] == [(z.WEAK, "Fine")]
    assert found[0]["message"].startswith("Fine: ")
    assert z.check(plate(zaa_min_z="0.25"), [obj("Off", zaa_enabled="0")]) == []
    (issue,) = z.check(plate(), [obj("Bad", zaa_min_z="0.3")])
    assert (issue["level"], issue["object_name"]) == ("error", "Bad")


def test_unreadable_values_say_nothing():
    assert z.check(plate(layer_height="x"), [obj()]) == []
    assert z.check(plate(zaa_min_z="x"), [obj()]) == []                        # read as the default
