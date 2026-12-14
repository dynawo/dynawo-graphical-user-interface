#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/modelica_inspector.py."""

import pytest

from backend.modelica_inspector import (
    InspectorError,
    ModelicaFolder,
    ModelicaInspector,
    _messages,
    read_instance,
    resolve_folder,
)
from backend.modelica_toolchain import Toolchain
from tests.fake_omc import FakeOmc, connector, extends, parameter, small_library, variable

TOOLS = Toolchain("/dyn", "/dyn/OpenModelica", "1.24.5", "/dyn/ddb")


@pytest.fixture
def make_inspector():
    def _make(models=None, folder=None, **kwargs):
        started = []

        def factory(_tools):
            started.append(FakeOmc(models if models is not None else small_library(), **kwargs))
            return started[-1]
        inspector = ModelicaInspector(TOOLS, folder or ModelicaFolder("/dyn/ddb", "/dyn/ddb"), factory)
        return inspector, started
    return _make


# ── Reading an instance ──────────────────────────────────────────────────────

def test_connectors_have_type_direction_and_quantity():
    info = read_instance("M", {"elements": [
        connector("u", "RealInput"), connector("b", "BooleanOutput"),
        connector("UPu", "VoltageModulePuInput"), connector("x", "PerUnitInput"), connector("terminal", "ACPower")]})
    assert [(c.name, c.type, c.direction, c.quantity) for c in info.connectors] == [
        ("u", "Real", "input", None), ("b", "Boolean", "output", None),
        ("UPu", "Real", "input", "VoltageModulePu"), ("x", "Real", "input", None), ("terminal", "ACPower", None, None)]


def test_complex_connector_takes_its_direction_from_its_base_class():
    part = {"$kind": "component", "name": "re", "type": "Real"}
    type_ = {"name": "Lib.ComplexVoltagePuOutput", "restriction": "connector", "elements": [
        {"$kind": "extends", "baseClass": {"name": "Lib.ComplexOutput", "restriction": "connector",
                                           "prefixes": {"direction": "output"},
                                           "elements": [part, {**part, "name": "im"}]}}]}
    info = read_instance("M", {"elements": [{"$kind": "component", "name": "uPu", "type": type_}]})
    assert [(c.type, c.direction) for c in info.connectors] == [("Complex", "output")]


def test_inherited_elements_tell_where_they_come_from():
    info = read_instance("M", {"elements": [extends("Base", connector("u")), connector("v")]})
    assert {c.name: c.inherited_from for c in info.connectors} == {"u": "Base", "v": None}


def test_protected_disabled_and_constant_elements_are_left_out():
    info = read_instance("M", {"elements": [
        connector("hidden", prefixes={"public": False}), connector("off", condition=False),
        connector("off2", condition={"binding": False}), connector("on", condition={"binding": True}),
        {"$kind": "component", "name": "pi", "type": "Real", "prefixes": {"variability": "constant"}}]})
    assert [c.name for c in info.connectors] == ["on"]
    assert info.variables == ("on",)


def test_parameters_tell_whether_they_have_a_value():
    info = read_instance("M", {"elements": [parameter("a"), parameter("b", 2), variable("x")]})
    assert [(p.name, p.has_value) for p in info.parameters] == [("a", False), ("b", True)]
    assert info.variables == ("x",)


def test_array_connector_keeps_its_dimensions():
    info = read_instance("M", {"elements": [connector("u", dims={"absyn": ["n"], "typed": ["3"]})]})
    assert info.connectors[0].dims == ("3",)


# ── Folders ──────────────────────────────────────────────────────────────────

@pytest.fixture
def library(tmp_path):
    for package in ("Dynawo", "Dynawo/Electrical"):
        (tmp_path / "ddb" / package).mkdir(parents=True)
        (tmp_path / "ddb" / package / "package.mo").write_text("")
    return tmp_path / "ddb"


@pytest.mark.parametrize("inside", ["", "Dynawo", "Dynawo/Electrical"])
def test_folder_of_a_library_uses_that_library(library, inside):
    folder = resolve_folder(str(library / inside), "/default")
    assert (folder.library_dir, folder.extra) == (str(library), ())


def test_other_folder_adds_its_models_to_the_default_library(tmp_path):
    (tmp_path / "Mine.mo").write_text("model Mine end Mine;")
    (tmp_path / "Pack").mkdir()
    (tmp_path / "Pack" / "package.mo").write_text("package Pack end Pack;")
    (tmp_path / "notes.txt").write_text("")
    folder = resolve_folder(str(tmp_path), "/default")
    assert folder.library_dir == "/default"
    assert folder.extra == (str(tmp_path / "Mine.mo"), str(tmp_path / "Pack" / "package.mo"))


def test_folder_without_model_is_refused(tmp_path):
    with pytest.raises(InspectorError, match="No Modelica model"):
        resolve_folder(str(tmp_path), "/default")
    with pytest.raises(InspectorError, match="not a folder"):
        resolve_folder(str(tmp_path / "nowhere"), "/default")


# ── Inspector ────────────────────────────────────────────────────────────────

def test_omc_starts_at_the_first_reading_only(make_inspector):
    inspector, started = make_inspector()
    assert started == []
    assert "Dynawo.Gen" in inspector.classes()
    inspector.model("Dynawo.Gen")
    assert len(started) == 1


def test_a_name_that_is_not_a_listed_model_never_reaches_omc(make_inspector):
    inspector, started = make_inspector()
    with pytest.raises(InspectorError):
        inspector.model('system("rm")')
    assert not any("system" in e for e in started[0].sent)


def test_model_is_read_once(make_inspector):
    inspector, started = make_inspector()
    inspector.model("Dynawo.Gen")
    inspector.model("Dynawo.Gen")
    assert sum(e.startswith("getModelInstance") for e in started[0].sent) == 1


def test_reload_reads_again_and_stops_the_previous_omc(make_inspector):
    models = small_library()
    inspector, started = make_inspector(models)
    inspector.model("Dynawo.Gen")
    models["Dynawo.Gen"] = ("Gen.mo", [connector("renamed")])
    inspector.reload()
    assert [c.name for c in inspector.model("Dynawo.Gen").connectors] == ["renamed"]
    assert started[0].closed and not started[1].closed


def test_failed_reload_keeps_what_was_loaded(make_inspector):
    inspector, started = make_inspector()
    inspector.classes()
    inspector._factory = lambda _tools: FakeOmc(small_library(), broken={"/dyn/ddb/Dynawo/package.mo"})
    with pytest.raises(InspectorError) as error:
        inspector.reload()
    assert (error.value.messages[0].line, error.value.messages[0].column) == (3, 7)
    assert "Dynawo.Gen" in inspector.classes()
    assert not started[0].closed


def test_added_file_with_an_error_does_not_hide_the_others(make_inspector, tmp_path):
    good, bad = tmp_path / "Good.mo", tmp_path / "Bad.mo"
    for file in (good, bad):
        file.write_text("model")
    models = {**small_library(), "Good": (str(good), [])}
    inspector, _ = make_inspector(models, ModelicaFolder(str(tmp_path), "/dyn/ddb", (str(bad), str(good))),
                                  broken={str(bad)})
    assert "Good" in inspector.classes()
    assert [(m.file, m.line) for m in inspector.problems()] == [(str(bad), 3)]


@pytest.mark.parametrize("name,text", [("Alone", "within Dynawo.Electrical;\nmodel Alone end Alone;"),
                                       ("Modelica", "package Modelica end Modelica;")])
def test_added_file_that_cannot_stand_alone_is_reported(make_inspector, tmp_path, name, text):
    file = tmp_path / f"{name}.mo"
    file.write_text(text)
    inspector, started = make_inspector(folder=ModelicaFolder(str(tmp_path), "/dyn/ddb", (str(file),)))
    assert len(inspector.problems()) == 1
    assert not any(e.startswith("loadFile") and str(file) in e for e in started[0].sent)


def _no_value(*names):
    return "".join(f"[f.mo:1:1-1:2:writable] Error: Parameter {n} has neither value nor start value, and is fixed\n"
                   for n in names)


def test_mandatory_parameters_come_from_the_flat_model(make_inspector):
    flat = ('"class Dynawo.Gen\n  parameter Real Gain(unit = \\"1\\") = 0.0;\n  parameter Real lim.u0 = 0.0;\n'
            '  parameter enumeration(A, B) Mode = 1;\n  parameter Boolean Trip[1] = false;\n'
            '  parameter Boolean Trip[2] = false;\nend;"')
    inspector, _ = make_inspector(flat={"Dynawo.Gen": (flat, _no_value("Gain", "lim.u0", "Mode", "Trip", "Gain"))})
    assert inspector.mandatory_parameters("Dynawo.Gen") == {
        "Gain": "Real", "lim.u0": "Real", "Mode": "Integer", "Trip[1]": "Boolean", "Trip[2]": "Boolean"}


def test_discrete_variable_without_equation_is_no_obstacle(make_inspector):
    error = "Error: Following variable is discrete, but does not appear on the LHS of a when-statement: 'tap'.\n"
    inspector, _ = make_inspector(flat={"Dynawo.Gen": ('""\n', _no_value("SNom") + error)})
    assert inspector.mandatory_parameters("Dynawo.Gen") == {"SNom": "Real"}


def test_model_that_cannot_be_instantiated(make_inspector):
    inspector, _ = make_inspector(flat={"Dynawo.Gen": ('""\n', _no_value("SNom") + "Error: Type mismatch in x\n")})
    with pytest.raises(InspectorError, match="Type mismatch in x"):
        inspector.mandatory_parameters("Dynawo.Gen")
    with pytest.raises(InspectorError, match="not a model"):
        inspector.mandatory_parameters("quit()")


def test_bases_are_listed_the_closest_first():
    info = read_instance("M", {"elements": [extends("A", extends("Far")), extends("B")]})
    assert info.bases == ("A", "B", "Far")


def test_omc_that_died_is_started_again(make_inspector):
    inspector, started = make_inspector()
    inspector.classes()
    started[0].usable = False
    assert "Dynawo.Gen" in inspector.classes()
    assert len(started) == 2


def test_idle_and_close(make_inspector):
    inspector, started = make_inspector()
    assert not inspector.idle(-1)
    inspector.classes()
    assert inspector.idle(-1) and not inspector.idle(60)
    inspector.close()
    assert started[0].closed and not inspector.idle(-1)


def test_messages_of_an_ompython_error():
    error = ("OMC error occurred for 'x':\n"
             "00: [syntax:warning:2] [/a.mo:false:1:1:1:2] Only a warning\n"
             "01: [syntax:error:2] [/a.mo:false:28:14:28:14] Missing token:\n SEMICOLON\n"
             "02: [scripting:error:184] [:false:0:0:0:0] Failed to load")
    assert [m.to_dict() for m in _messages(error)] == [
        {"message": "Missing token:\n SEMICOLON", "file": "/a.mo", "line": 28, "column": 14},
        {"message": "Failed to load", "file": None, "line": None, "column": None}]
