#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/sources_check.py, with a fake OMC."""

import os
import re

import pytest

from backend.dynawo_sources import make_plan
from backend.model_assembly import Assembly, Unit
from backend.modelica_inspector import ModelicaFolder, ModelicaInspector
from backend.modelica_toolchain import Toolchain
from backend.sources_check import check_in_sources
from tests.fake_omc import FakeOmc
from tests.fake_sources import make_sources

TOOLS = Toolchain("/dyn", "/dyn/OpenModelica", "1.24.5", "/dyn/ddb")
MYGEN = "Dynawo.Machines.MyGen"


@pytest.fixture
def plan(tmp_path):
    """The plan of an assembly using MyGen, a model of the user copied to Dynawo.Machines."""
    modelica = make_sources(tmp_path / "src")
    (modelica / "Dynawo" / "Machines" / "package.mo").write_text("")
    own = tmp_path / "own"
    own.mkdir()
    (own / "MyGen.mo").write_text("model MyGen\nend MyGen;\n")
    page = {"MyGen": (str(own / "MyGen.mo"), [])}
    inspector = ModelicaInspector(TOOLS, ModelicaFolder(str(own), "/dyn/ddb", (str(own / "MyGen.mo"),)),
                                  lambda _t: FakeOmc(page))
    return make_plan(str(modelica), Assembly("MyAssembly", [Unit("gen", "MyGen")]), "", inspector,
                     {"MyGen": "Dynawo.Machines"})


class SourcesOmc(FakeOmc):
    """Reads the library it is given: the models are the .mo files there."""

    def send(self, expression: str) -> str:
        if match := re.match(r'loadFile\("(.*)/Dynawo/package.mo"\)', expression):
            self.read = {os.path.relpath(os.path.join(folder, f), match.group(1)): open(os.path.join(folder, f)).read()
                         for folder, _, files in os.walk(match.group(1)) for f in files}
            self.models = {"Dynawo." + f[:-3].replace("/", ".").removeprefix("Dynawo."): (f, [])
                           for f in self.read if f.endswith(".mo") and not f.endswith("package.mo")}
        return super().send(expression)


@pytest.fixture
def omc(monkeypatch):
    started = []

    def start(_tools):
        started.append(SourcesOmc({}))
        return started[-1]
    monkeypatch.setattr("backend.modelica_inspector.OmcSession", start)
    return started


def test_assembly_is_read_with_the_sources_as_they_would_be(plan, omc):
    assert check_in_sources(plan, TOOLS, list(plan.fixes), ["copy:MyGen"]) == []
    read = omc[0].read
    assert read["Dynawo/Machines/MyGen.mo"].startswith("within Dynawo.Machines;")
    assert read["Dynawo/Machines/package.order"] == "Alternator\nMyGen\n"
    assert "CMakeLists.txt" not in " ".join(read) and omc[0].closed
    # Nothing written in the sources.
    assert not os.path.exists(plan.copies[0].files[0].target)


def test_copy_refused_is_not_in_the_sources_checked(plan, omc):
    assert check_in_sources(plan, TOOLS, [], []) == [f"{MYGEN} is not in the sources"]
    assert "Dynawo/Machines/MyGen.mo" not in omc[0].read
