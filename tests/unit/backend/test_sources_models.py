#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/sources_models.py."""

import hashlib

import pytest

from backend.sources_models import default_package, dynawo_packages, library_copies, model_text, plan_copies, xml_text
from tests.fake_sources import make_sources

MACHINES = "Dynawo.Machines"


@pytest.fixture
def modelica(tmp_path):
    return make_sources(tmp_path / "src")


@pytest.fixture
def own(tmp_path):
    """A folder of models of the user: MyGen, with its .extvar."""
    folder = tmp_path / "own"
    folder.mkdir()
    (folder / "MyGen.mo").write_text('within ;\nmodel MyGen "Mine"\n  extends Dynawo.Machines.Alternator;\nend MyGen;\n')
    (folder / "MyGen.extvar").write_text("<?xml version='1.0' encoding='UTF-8'?>\n<external_variables/>\n")
    return folder


def _own(folder, name="MyGen", bases=("Dynawo.Machines.Alternator",)):
    return {name: (str(folder / f"{name.rpartition('.')[2]}.mo"), bases)}


# ── Contents ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("head", ["", "within ;\n", "within MyPkg;\n", "// A model\nwithin MyPkg.Sub;\n"])
def test_moved_model_declares_its_package_once(head):
    text = model_text(f"{head}model MyGen\nend MyGen;\n", MACHINES, {}, "MyGen", 2026)
    assert text.startswith(f"within {MACHINES};\n\n/*\n* Copyright (c) 2026, RTE")
    assert text.count("within") == 1 and text.count("Copyright") == 1 and "model MyGen\nend MyGen;" in text


def test_licence_is_not_added_twice():
    text = model_text("within ;\n/* Copyright (c) 2020, me */\nmodel A end A;\n", MACHINES, {}, "A", 2026)
    assert text.count("Copyright") == 1


def test_references_to_the_other_models_moved_are_renamed():
    renames = {"MyPkg.Base": f"{MACHINES}.Base", "MyGen": f"{MACHINES}.MyGen"}
    text = model_text("within MyPkg;\nmodel MyGen\n  extends MyPkg.Base;\n  MyPkg.BaseX x;\nend MyGen;\n",
                      MACHINES, renames, "MyGen", 2026)
    assert f"extends {MACHINES}.Base;" in text and "MyPkg.BaseX x;" in text and "end MyGen;" in text


def test_licence_of_an_xml_file_comes_after_its_declaration():
    text = xml_text("<?xml version='1.0' encoding='UTF-8'?>\n<external_variables/>\n", 2026)
    assert text.startswith("<?xml version='1.0' encoding='UTF-8'?>\n<!--\n    Copyright (c) 2026, RTE")
    assert text.endswith("-->\n<external_variables/>\n") and xml_text(text, 2027) == text


# ── Packages ─────────────────────────────────────────────────────────────────

def test_packages_of_the_sources(modelica):
    (modelica / "Dynawo" / "Machines" / "package.mo").write_text("")
    assert dynawo_packages(str(modelica)) == ["Dynawo", MACHINES]


def test_package_of_the_closest_dynawo_model_extended():
    known = {"Dynawo", MACHINES}
    assert default_package(("MyBase", "Dynawo.Machines.Alternator", "Dynawo.Base"), known) == MACHINES
    assert default_package(("Dynawo.Other.Model",), known) is None


# ── Own models ───────────────────────────────────────────────────────────────

def test_own_model_goes_to_the_package_of_what_it_extends(modelica, own):
    (modelica / "Dynawo" / "Machines" / "package.mo").write_text("")
    copies, renames, problems = plan_copies(str(modelica), _own(own), {}, 2026)
    assert renames == {"MyGen": f"{MACHINES}.MyGen"} and problems == []
    copy = copies[0]
    assert (copy.id, copy.name, copy.state, copy.proposed) == ("copy:MyGen", f"{MACHINES}.MyGen", "new", True)
    assert [f.target for f in copy.files] == [str(modelica / "Dynawo/Machines/MyGen.mo"),
                                              str(modelica / "Dynawo/Machines/MyGen.extvar")]
    assert copy.files[0].content.startswith(f"within {MACHINES};".encode())
    assert b"Copyright (c) 2026" in copy.files[1].content


def test_package_chosen_by_the_user(modelica, own):
    copies, renames, _ = plan_copies(str(modelica), _own(own), {"MyGen": "Dynawo"})
    assert renames["MyGen"] == "Dynawo.MyGen" and copies[0].files[0].target == str(modelica / "Dynawo/MyGen.mo")


def test_model_whose_package_is_not_known_waits_for_a_choice(modelica, own):
    copies, renames, _ = plan_copies(str(modelica), _own(own, bases=("Other.Base",)), {"MyGen": "Dynawo.Nowhere"})
    assert renames == {} and (copies[0].name, copies[0].files) == (None, ())


def test_model_that_is_not_alone_in_its_file(modelica, own):
    copies, _, problems = plan_copies(str(modelica), {"MyGen": (str(own / "Models.mo"), ())}, {})
    assert copies == [] and problems == ["MyGen is not alone in its file Models.mo: copy it into the sources yourself"]


def test_copy_replacing_a_file_of_the_sources_is_not_proposed(modelica, own):
    (modelica / "Dynawo" / "Machines" / "package.mo").write_text("")
    (modelica / "Dynawo" / "Machines" / "MyGen.mo").write_text("model MyGen end MyGen;\n")
    copy = plan_copies(str(modelica), _own(own), {}, 2026)[0][0]
    assert (copy.state, copy.proposed) == ("different", False)
    assert copy.files[0].diff().startswith("--- in the sources\n+++ copied\n")


# ── Library models ───────────────────────────────────────────────────────────

@pytest.fixture
def ddb(tmp_path, modelica):
    """A library holding Alternator: its .mo as in the sources, an .extvar that differs and a .mandatoryParam
    the sources do not have."""
    folder = tmp_path / "ddb" / "Dynawo" / "Machines"
    folder.mkdir(parents=True)
    (folder / "Alternator.mo").write_text((modelica / "Dynawo/Machines/Alternator.mo").read_text())
    (folder / "Alternator.extvar").write_text("<external_variables><variable id='a'/></external_variables>\n")
    (folder / "Alternator.mandatoryParam").write_text("<mandatoryParameters/>\n")
    return folder


def _reasons(copies):
    return {c.part: (c.reason, c.proposed) for c in copies}


def test_files_of_library_models_that_are_not_those_of_the_sources(modelica, ddb):
    copies = library_copies(str(modelica), {"Dynawo.Machines.Alternator": str(ddb / "Alternator.mo")}, {})
    assert _reasons(copies) == {".extvar": ("differs", False), ".mandatoryParam": ("missing", True)}
    assert copies[0].id == "copy:Dynawo.Machines.Alternator.extvar" and copies[0].name == "Dynawo.Machines.Alternator"


def test_file_written_on_the_page_is_proposed(modelica, ddb):
    extvar = ddb / "Alternator.extvar"
    written = {str(extvar.resolve()): hashlib.sha256(extvar.read_bytes()).hexdigest()}
    copies = library_copies(str(modelica), {"Dynawo.Machines.Alternator": str(ddb / "Alternator.mo")}, written)
    assert _reasons(copies)[".extvar"] == ("page", True)
    # Changed since: no longer the page's.
    extvar.write_text("<external_variables/>\n<!-- by hand -->\n")
    copies = library_copies(str(modelica), {"Dynawo.Machines.Alternator": str(ddb / "Alternator.mo")}, written)
    assert _reasons(copies)[".extvar"] == ("differs", False)


def test_model_missing_in_the_sources_is_not_proposed(modelica, ddb):
    (ddb / "Exciter.mo").write_text("model Exciter end Exciter;\n")
    copies = library_copies(str(modelica), {"Dynawo.Machines.Exciter": str(ddb / "Exciter.mo")}, {})
    assert _reasons(copies) == {".mo": ("missing", False)}
