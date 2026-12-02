#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/connection_suggestions.py."""

import pytest

from backend.connection_suggestions import SAME_NAME, SHARED_SIGNAL, SIMILAR, suggest
from backend.modelica_inspector import read_instance
from tests.fake_omc import connector, small_library


@pytest.fixture
def units():
    library = small_library()
    read = lambda name: read_instance(name, {"elements": library[name][1]})
    return {"gen": read("Dynawo.Gen"), "reg": read("Dynawo.Reg")}


def _of(suggestions, unit, variable):
    return next(s for s in suggestions if (s.unit, s.connector.name) == (unit, variable))


def test_outputs_get_no_suggestion(units):
    assert {s.connector.direction for s in suggest(units)} == {"input", None}


def test_same_name_is_proposed_even_when_not_expected(units):
    best = _of(suggest(units, {"gen": set(), "reg": set()}), "gen", "efdPu").proposed
    assert (best.unit, best.variable, best.reason) == ("reg", "efdPu", SAME_NAME)


def test_names_differing_by_case_are_the_same():
    a = read_instance("A", {"elements": [connector("efdPu", "RealInput")]})
    b = read_instance("B", {"elements": [connector("EfdPu", "RealOutput")]})
    proposed = suggest({"a": a, "b": b}, {"a": set(), "b": set()})[0].proposed
    assert (proposed.variable, proposed.reason) == ("EfdPu", SAME_NAME)


def test_description_tells_two_close_names_apart(units):
    suggestion = _of(suggest(units), "reg", "UsPu")
    assert [c.variable for c in suggestion.candidates][:2] == ["UStatorPu", "UPu"]
    assert (suggestion.proposed.variable, suggestion.proposed.reason) == ("UStatorPu", SIMILAR)


def test_similar_is_offered_but_not_proposed_on_an_optional_input(units):
    suggestion = _of(suggest(units, {"gen": set(), "reg": set()}), "reg", "UsPu")
    assert suggestion.proposed is None
    assert suggestion.candidates[0].variable == "UStatorPu"


def test_two_inputs_are_offered_as_a_shared_signal_never_proposed(units):
    suggestion = _of(suggest(units), "gen", "switchOffSignal1")
    assert [(c.unit, c.variable, c.reason) for c in suggestion.candidates] == [
        ("reg", "switchOffSignal1", SHARED_SIGNAL)]
    assert suggestion.proposed is None


def test_terminals_are_offered_together():
    unit = lambda: read_instance("M", {"elements": [connector("terminal", "ACPower")]})
    suggestion = suggest({"a": unit(), "b": unit()})[0]
    assert [(c.unit, c.reason) for c in suggestion.candidates] == [("b", SHARED_SIGNAL)]


def test_types_and_dimensions_must_match():
    a = read_instance("A", {"elements": [connector("u", "RealInput")]})
    b = read_instance("B", {"elements": [connector("u", "BooleanOutput"),
                                         connector("v", "RealOutput", dims={"typed": ["2"]})]})
    assert suggest({"a": a, "b": b})[0].candidates == []


def test_a_model_used_twice_is_not_connected_to_itself(units):
    twice = {"reg1": units["reg"], "reg2": units["reg"]}
    for suggestion in suggest(twice):
        assert all(c.unit != suggestion.unit for c in suggestion.candidates)
