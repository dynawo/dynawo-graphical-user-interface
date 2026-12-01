#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/model_files.py."""

import os

import pytest

from backend.extvar_file import ExternalVariable, read_extvar
from backend.model_files import (
    ModelFileConflict,
    ModelFileError,
    extvar_report,
    mandatory_report,
    read_mandatory,
    write_extvar,
    write_mandatory,
)
from backend.modelica_inspector import ModelicaFolder, ModelicaInspector
from backend.modelica_toolchain import Toolchain
from tests.fake_omc import FakeOmc, connector, extends, parameter

NS = "http://www.rte-france.com/dynawo"
HEADER = "<?xml version='1.0' encoding='UTF-8'?>\n<!-- A licence -->\n"


def _extvar(*variables: str) -> str:
    return f'{HEADER}<external_variables xmlns="{NS}">{"".join(variables)}</external_variables>'


def _mandatory(*parameters: str) -> str:
    return f'{HEADER}<mandatoryParameters>{"".join(parameters)}</mandatoryParameters>'


@pytest.fixture
def lib(tmp_path):
    """Inspector of a regulator Dynawo.Own extending Dynawo.Reg, files in tmp_path."""
    base = [connector("UsPu", "RealInput"), connector("UsRefPu", "RealInput"), connector("EfdPu", "RealOutput")]
    models = {
        "Dynawo.Reg": (str(tmp_path / "Reg.mo"), base + [parameter("Gain")]),
        "Dynawo.Own": (str(tmp_path / "Own.mo"), [
            extends("Dynawo.Reg", *base), connector("uExtra", "RealInput"), connector("trip", "BooleanInput"),
            parameter("Gain"), parameter("KExtra"), parameter("T", 1.0)]),
        "Dynawo.Plain": (str(tmp_path / "Plain.mo"), [connector("y", "RealOutput"), parameter("T", 1.0)]),
        "Dynawo.Terminal": (str(tmp_path / "Terminal.mo"), [
            connector("terminal", "ACPower"), connector("n", "IntegerInput"),
            connector("u", "BooleanInput", dims={"typed": ["4"]})]),
        "Dynawo.Inside": (str(tmp_path / "package.mo"), []),
    }
    (tmp_path / "Reg.extvar").write_text(_extvar('<variable id="UsPu" type="continuous"/>',
                                                 '<variable id="UsRefPu" type="continuous" optional="true"/>'))
    tools = Toolchain("/dyn", "/dyn/OpenModelica", "1.24.5", str(tmp_path))
    return ModelicaInspector(tools, ModelicaFolder(str(tmp_path), str(tmp_path)), lambda _t: FakeOmc(models))


# ── .mandatoryParam ──────────────────────────────────────────────────────────

def test_missing_mandatory_file(lib):
    report = mandatory_report(lib, "Dynawo.Own")
    assert report.state == "missing" and report.token is None
    assert report.content == [{"name": "Gain", "type": "DOUBLE"}, {"name": "KExtra", "type": "DOUBLE"}]


def test_nothing_to_write_and_no_file(lib):
    assert mandatory_report(lib, "Dynawo.Plain").state == "not_needed"
    assert extvar_report(lib, "Dynawo.Plain").state == "not_needed"


def test_parameter_added_to_the_model_is_reported(lib, tmp_path):
    (tmp_path / "Own.mandatoryParam").write_text(_mandatory(
        '<mandatoryParameter name="Gain" type="DOUBLE"/>', '<mandatoryParameter name="Old" type="DOUBLE"/>'))
    report = mandatory_report(lib, "Dynawo.Own")
    assert report.state == "different"
    assert [p["name"] for p in report.missing] == ["KExtra"]
    assert [p["name"] for p in report.unknown] == ["Old"]


def test_a_different_type_alone_is_no_difference(lib, tmp_path):
    (tmp_path / "Own.mandatoryParam").write_text(_mandatory(
        '<mandatoryParameter name="Gain" type="INT"/>', '<mandatoryParameter name="KExtra" type="DOUBLE"/>'))
    report = mandatory_report(lib, "Dynawo.Own")
    assert report.state == "ok"
    assert report.types == [{"name": "Gain", "file": "INT", "model": "DOUBLE"}]


def test_unreadable_mandatory_file(lib, tmp_path):
    (tmp_path / "Own.mandatoryParam").write_text("<mandatoryParameters>")
    assert mandatory_report(lib, "Dynawo.Own").state == "unreadable"


def test_mandatory_file_is_written_and_then_matches(lib, tmp_path):
    write_mandatory(lib, "Dynawo.Own", None)
    assert read_mandatory(str(tmp_path / "Own.mandatoryParam")) == {"Gain": "DOUBLE", "KExtra": "DOUBLE"}
    assert mandatory_report(lib, "Dynawo.Own").state == "ok"


def test_update_keeps_the_comments_at_the_top_and_the_mode(lib, tmp_path):
    path = tmp_path / "Own.mandatoryParam"
    path.write_text(_mandatory())
    os.chmod(path, 0o640)
    write_mandatory(lib, "Dynawo.Own", mandatory_report(lib, "Dynawo.Own").token)
    assert "<!-- A licence -->" in path.read_text() and "KExtra" in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o640
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Own.mandatoryParam", "Reg.extvar"]


def test_file_changed_meanwhile_is_not_overwritten(lib, tmp_path):
    path = tmp_path / "Own.mandatoryParam"
    path.write_text(_mandatory())
    with pytest.raises(ModelFileConflict):
        write_mandatory(lib, "Dynawo.Own", None)
    assert path.read_text() == _mandatory()


def test_folder_that_cannot_be_written(lib, tmp_path):
    os.chmod(tmp_path, 0o500)
    try:
        if os.access(tmp_path, os.W_OK):
            pytest.skip("permissions are not enforced here")
        with pytest.raises(ModelFileError, match="cannot be written"):
            write_mandatory(lib, "Dynawo.Own", None)
    finally:
        os.chmod(tmp_path, 0o700)


def test_model_without_a_file_of_its_own(lib):
    with pytest.raises(ModelFileError, match="file of its own"):
        mandatory_report(lib, "Dynawo.Inside")


# ── .extvar ──────────────────────────────────────────────────────────────────

def test_missing_extvar_is_proposed_from_the_parent_and_the_model(lib):
    report = extvar_report(lib, "Dynawo.Own")
    assert report.state == "missing"
    assert [(v["id"], v["type"], v["optional"], v["source"]) for v in report.content] == [
        ("UsPu", "continuous", False, "inherited"), ("UsRefPu", "continuous", True, "inherited"),
        ("uExtra", "continuous", False, "model"), ("trip", "discrete", False, "model")]


def test_terminals_integers_and_arrays(lib):
    content = extvar_report(lib, "Dynawo.Terminal").content
    assert [(v["id"], v["type"], v["size"]) for v in content] == [
        ("terminal.V.re", "continuous", None), ("terminal.V.im", "continuous", None),
        ("n", "discrete", None), ("u", "discreteArray", 4)]


def test_extvar_not_following_the_model(lib, tmp_path):
    (tmp_path / "Own.extvar").write_text(_extvar(
        '<variable id="UsPu" type="continuous"/>', '<variable id="trip" type="continuous"/>',
        '<variable id="gone" type="continuous"/>'))
    report = extvar_report(lib, "Dynawo.Own")
    assert report.state == "different"
    assert [v["id"] for v in report.missing] == ["UsRefPu", "uExtra"]
    assert [v["id"] for v in report.unknown] == ["gone"]
    assert report.types == [{"id": "trip", "file": "continuous", "model": "Boolean"}]
    assert [(v["id"], v["source"]) for v in report.content] == [
        ("UsPu", "file"), ("trip", "file"), ("UsRefPu", "inherited"), ("uExtra", "model")]


def test_declaration_of_a_variable_that_is_not_a_connector_is_accepted(lib, tmp_path):
    (tmp_path / "Reg.extvar").write_text(_extvar('<variable id="UsPu" type="continuous"/>',
                                                 '<variable id="UsRefPu" type="continuous"/>',
                                                 '<variable id="EfdPu" type="continuous"/>'))
    assert extvar_report(lib, "Dynawo.Reg").state == "ok"


def test_extvar_is_written_as_chosen(lib, tmp_path):
    write_extvar(lib, "Dynawo.Own", [
        ExternalVariable("UsPu", "continuous"), ExternalVariable("UsRefPu", "continuous", optional=True),
        ExternalVariable("uExtra", "continuous", default="0.5"), ExternalVariable("trip", "discrete", default="false")],
        None)
    written = read_extvar(str(tmp_path / "Own.extvar"))
    assert [(v.id, v.optional, v.default) for v in written.values()] == [
        ("UsPu", False, None), ("UsRefPu", True, None), ("uExtra", False, "0.5"), ("trip", False, "false")]
    assert extvar_report(lib, "Dynawo.Own").state == "ok"


@pytest.mark.parametrize("variables,message", [
    ([ExternalVariable("nope", "continuous")], "not a variable"),
    ([ExternalVariable("UsPu); quit(", "continuous")], "not a variable"),
    ([ExternalVariable("UsPu", "real")], "unknown type"),
    ([ExternalVariable("UsPu", "continuous"), ExternalVariable("UsPu", "continuous")], "declared twice"),
    ([ExternalVariable("UsPu", "continuousArray")], "needs its size"),
    ([ExternalVariable("UsPu", "continuous", default="0; x = 1")], "not a number"),
    ([], "no external variable"),
])
def test_wrong_declarations_are_refused(lib, tmp_path, variables, message):
    with pytest.raises(ModelFileError, match=message):
        write_extvar(lib, "Dynawo.Own", variables, None)
    assert not (tmp_path / "Own.extvar").exists()
