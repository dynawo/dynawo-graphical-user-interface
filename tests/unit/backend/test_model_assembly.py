#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/model_assembly.py and backend/extvar_file.py."""

import pytest

from backend.connection_suggestions import suggest
from backend.extvar_file import ExternalVariable, extvar_path, read_extvar
from backend.model_assembly import (
    Assembly,
    Connection,
    Unit,
    check,
    choices_for,
    expected_inputs,
    from_xml,
    input_state,
    is_identifier,
    open_inputs,
    propose_ids,
    read_assemblies,
    to_xml,
)
from backend.modelica_inspector import read_instance
from tests.fake_omc import connector, small_library


def _read(name):
    return read_instance(name, {"elements": small_library()[name][1]})


@pytest.fixture
def models():
    return {"gen": _read("Dynawo.Gen"), "reg": _read("Dynawo.Reg")}


@pytest.fixture
def inits():
    return {"gen": _read("Dynawo.Gen_INIT"), "reg": _read("Dynawo.Reg_INIT")}


@pytest.fixture
def assembly():
    return Assembly(
        "MyGenerator",
        [Unit("gen", "Dynawo.Gen", "Dynawo.Gen_INIT"), Unit("reg", "Dynawo.Reg", "Dynawo.Reg_INIT")],
        [Connection("reg", "efdPu", "gen", "efdPu"), Connection("reg", "UsPu", "gen", "UStatorPu")],
        [Connection("reg", "Efd0Pu", "gen", "Efd0Pu")])


def _errors(assembly, models, inits):
    return [i.message for i in check(assembly, models, inits) if i.level == "error"]


# ── Ids ──────────────────────────────────────────────────────────────────────

def test_ids_are_short_names_numbered_when_repeated():
    assert propose_ids(["Dynawo.A.Governor", "Dynawo.A.Governor", "Dynawo.B.VRProportional"]) == [
        "governor", "governor2", "VRProportional"]


def test_ids_avoid_those_already_taken_and_modelica_keywords():
    assert propose_ids(["X.Governor", "X.Block"], {"governor"}) == ["governor2", "block2"]


@pytest.mark.parametrize("text,valid", [("gen_1", True), ("1gen", False), ("gen.a", False), ("model", False),
                                        ("", False), ("gén", False)])
def test_identifiers(text, valid):
    assert is_identifier(text) is valid


# ── Checks ───────────────────────────────────────────────────────────────────

def test_a_good_assembly_has_no_issue(assembly, models, inits):
    assert check(assembly, models, inits) == []


def test_names_and_ids(assembly, models, inits):
    assembly.name = "1 bad"
    assembly.units.append(Unit("gen", "Dynawo.Gen"))
    errors = _errors(assembly, models, inits)
    assert any("'1 bad'" in e for e in errors) and any("Two models have the id 'gen'" in e for e in errors)


def test_empty_assembly(models, inits):
    assert _errors(Assembly("Empty"), models, inits) == ["The assembly has no model"]


@pytest.mark.parametrize("added,level", [(frozenset(), "error"), (frozenset({"MyGenerator"}), "warning")])
def test_name_already_in_the_dynawo_is_an_error_unless_added_by_the_gui(assembly, models, inits, added, level):
    issues = check(assembly, models, inits, frozenset({"MyGenerator"}), added)
    assert [i.level for i in issues] == [level]


@pytest.mark.parametrize("name", ["MyGenerator", "MyGenerator_INIT", "gen"])
def test_names_of_the_modelica_folder_are_refused(assembly, models, inits, name):
    issues = check(assembly, models, inits, packages=frozenset({"Dynawo", name}))
    assert [i.level for i in issues] == ["error"] and f"'{name}' is the name of a model or package" in issues[0].message


def test_unreadable_models(assembly, inits):
    errors = _errors(assembly, {}, inits)
    assert "'Dynawo.Gen' cannot be read" in errors


@pytest.mark.parametrize("connection,message", [
    (Connection("reg", "nope", "gen", "efdPu"), "'nope' is not a connector of 'reg'"),
    (Connection("ghost", "x", "gen", "efdPu"), "Unknown unit 'ghost'"),
    (Connection("reg", "efdPu", "gen", "switchOffSignal1"), "different types"),
    (Connection("reg", "efdPu", "gen", "UPu"), "Two outputs"),
    (Connection("reg", "UsPu", "reg", "UsPu"), "connected to itself"),
])
def test_wrong_connections_are_errors_on_that_connection(assembly, models, inits, connection, message):
    assembly.connects = [connection]
    issue = next(i for i in check(assembly, models, inits) if i.level == "error")
    assert message in issue.message and (issue.kind, issue.index) == ("connect", 0)


def test_input_fed_by_two_outputs(assembly, models, inits):
    assembly.connects.append(Connection("gen", "UPu", "reg", "UsPu"))
    assert any("several outputs: gen.UPu, gen.UStatorPu" in e for e in _errors(assembly, models, inits))


def test_connection_given_twice_is_a_warning(assembly, models, inits):
    assembly.connects.append(Connection("gen", "efdPu", "reg", "efdPu"))
    assert [(i.level, i.index) for i in check(assembly, models, inits)] == [("warning", 2)]


def test_two_inputs_can_share_a_signal(assembly, models, inits):
    assembly.connects.append(Connection("gen", "switchOffSignal1", "reg", "switchOffSignal1"))
    assert check(assembly, models, inits) == []


def test_init_connection_needs_an_init_model(assembly, models, inits):
    assembly.units[1] = Unit("reg", "Dynawo.Reg")
    del inits["reg"]
    assert any("'reg' has no INIT model" in e for e in _errors(assembly, models, inits))


# ── Inputs ───────────────────────────────────────────────────────────────────

EXTERNAL = {v.id: v for v in (
    ExternalVariable("UsPu", "continuous"), ExternalVariable("UsRefPu", "continuous", optional=True),
    ExternalVariable("stop", "discrete", default="false"), ExternalVariable("u.re", "continuous"))}


@pytest.mark.parametrize("variable,state", [("UsPu", "to_connect"), ("UsRefPu", "optional"), ("stop", "default"),
                                            ("u", "to_connect"), ("other", "undeclared")])
def test_state_of_an_open_input(variable, state):
    assert input_state(variable, EXTERNAL) == state


def test_inputs_of_a_model_without_extvar_are_all_expected(models):
    assert expected_inputs(models["reg"], None) == {"UsPu", "UsRefPu", "switchOffSignal1"}
    assert expected_inputs(models["reg"], EXTERNAL) == {"UsPu"}


def test_inputs_of_an_assembly(assembly, models):
    inputs = open_inputs(assembly, models, {"gen": None, "reg": EXTERNAL})
    assert {(i["unit"], i["variable"]): i["state"] for i in inputs} == {
        ("gen", "efdPu"): "connected", ("gen", "switchOffSignal1"): "no_extvar", ("reg", "UsPu"): "connected",
        ("reg", "UsRefPu"): "optional", ("reg", "switchOffSignal1"): "undeclared"}


def test_extvar_is_read_next_to_the_model(tmp_path):
    (tmp_path / "Reg.extvar").write_text(
        '<external_variables xmlns="http://www.rte-france.com/dynawo"><variable id="UsPu" type="continuous"/>'
        '<variable id="UsRefPu" type="continuous" optional="true"/><variable id="stop" type="discrete" '
        'defaultValue="false"/></external_variables>')
    variables = read_extvar(extvar_path(str(tmp_path / "Reg.mo")))
    assert [(v.id, v.optional, v.default) for v in variables.values()] == [
        ("UsPu", False, None), ("UsRefPu", True, None), ("stop", False, "false")]


def test_missing_or_broken_extvar(tmp_path):
    (tmp_path / "Bad.extvar").write_text("<external_variables>")
    assert read_extvar(str(tmp_path / "No.extvar")) is None
    assert read_extvar(str(tmp_path / "Bad.extvar")) is None


# ── XML ──────────────────────────────────────────────────────────────────────

def test_xml(assembly, assert_same_xml):
    assembly.units.append(Unit("extra", "Mine"))
    assert_same_xml(to_xml(assembly), "assembly/MyGenerator.expected.xml")


def test_array_connectors_join_only_with_the_same_size(inits):
    a = read_instance("A", {"elements": [connector("u", "RealInput", dims={"typed": ["2"]})]})
    b = read_instance("B", {"elements": [connector("y", "RealOutput", dims={"typed": ["3"]})]})
    assembly = Assembly("X", [Unit("a", "A"), Unit("b", "B")], [Connection("a", "u", "b", "y")])
    assert any("Real[2]" in e and "Real[3]" in e for e in _errors(assembly, {"a": a, "b": b}, {}))


# ── Reopening ────────────────────────────────────────────────────────────────

def _rebuilt(choices, manual, suggestions) -> set[frozenset]:
    """Connections the page makes from choices and proposals."""
    built = {frozenset(c.ends()) for c in manual}
    for s in suggestions:
        key = f"{s.unit}.{s.connector.name}"
        proposed = f"{s.proposed.unit}.{s.proposed.variable}" if s.proposed else None
        source = choices.get(key, proposed)
        if source:
            unit, _, variable = source.partition(".")
            built.add(frozenset(((s.unit, s.connector.name), (unit, variable))))
    return built


@pytest.mark.parametrize("connections", [
    [],
    [Connection("reg", "efdPu", "gen", "efdPu")],
    [Connection("gen", "efdPu", "reg", "efdPu"), Connection("reg", "UsPu", "gen", "UPu")],
    [Connection("gen", "switchOffSignal1", "reg", "switchOffSignal1")],
    [Connection("gen", "UPu", "gen", "UStatorPu"), Connection("reg", "gone", "gen", "efdPu")],
])
def test_choices_give_back_the_connections_whatever_is_proposed(models, connections):
    suggestions = suggest(models)
    choices, manual = choices_for(connections, suggestions)
    assert _rebuilt(choices, manual, suggestions) == {frozenset(c.ends()) for c in connections}


def test_connections_that_are_those_proposed_need_no_choice(models):
    suggestions = suggest(models)
    proposed = [Connection(s.unit, s.connector.name, s.proposed.unit, s.proposed.variable)
                for s in suggestions if s.proposed]
    assert proposed and choices_for(proposed, suggestions) == ({}, [])


def test_xml_is_read_back(assembly):
    assert from_xml(to_xml(assembly)) == assembly


@pytest.mark.parametrize("content", [b"", b"not xml", b"<a/>"])
def test_xml_without_assembly(content):
    with pytest.raises(ValueError):
        from_xml(content)


def _file(models: str) -> bytes:
    return f'''<dyn:dynamicModelsArchitecture xmlns:dyn="http://www.rte-france.com/dynawo">
      <!-- a comment -->{models}
      <dyn:macroConnector id="plain"><dyn:connect var1="y" var2="u"/><dyn:initConnect var1="y0" var2="u0"/></dyn:macroConnector>
      <dyn:macroConnector id="indexed"><dyn:connect var1="y_@INDEX@_" var2="u"/></dyn:macroConnector>
    </dyn:dynamicModelsArchitecture>'''.encode()


def test_macro_connections_are_read_as_connections():
    read, = read_assemblies(_file('''<dyn:modelicaModel id="M">
      <dyn:connect id1="a" var1="p" id2="b" var2="q"/><dyn:macroConnect connector="plain" id1="a" id2="b"/></dyn:modelicaModel>'''))
    assert read.assembly.connects == [Connection("a", "p", "b", "q"), Connection("a", "y", "b", "u")]
    assert read.assembly.init_connects == [Connection("a", "y0", "b", "u0")] and read.left_out == []


@pytest.mark.parametrize("content,expected", [
    ('<dyn:macroConnect connector="indexed" id1="a" id2="b"/>', "macroConnect 'indexed'"),
    ('<dyn:macroConnect connector="nowhere" id1="a" id2="b"/>', "macroConnect 'nowhere'"),
    ('<dyn:staticRef var="v" staticVar="p"/>', "static references"),
    ('<dyn:unitDynamicModel id="a" name="A" moFile="A.mo"/>', "moFile of 'a'"),
])
def test_what_is_left_out_is_told(content, expected):
    read, = read_assemblies(_file(f'<dyn:modelicaModel id="M">{content}</dyn:modelicaModel>'))
    assert len(read.left_out) == 1 and expected in read.left_out[0]


@pytest.mark.parametrize("value,told", [("false", True), ("0", True), ("true", False)])
def test_options_not_handled_are_told_unless_they_are_the_default(value, told):
    read, = read_assemblies(_file(f'<dyn:modelicaModel id="M" useAliasing="{value}"/>'))
    assert bool(read.left_out) is told


def test_several_assemblies_in_a_file():
    found = read_assemblies(_file('<dyn:modelicaModel id="A"/><dyn:modelicaModel id="B"/>'))
    assert [r.assembly.name for r in found] == ["A", "B"]
