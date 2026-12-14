#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/dynawo_sources.py."""

import os

import pytest
from lxml import etree

from backend.dynawo_sources import (
    SourcesConflict,
    SourcesError,
    add_to_cmake,
    add_to_list,
    add_to_order,
    apply_plan,
    check_model,
    find_sources,
    host_path,
    make_plan,
    source_xml,
    sources_of,
    sources_version,
)
from backend.model_assembly import Assembly, Connection, Unit, from_xml
from backend.modelica_inspector import ModelicaFolder, ModelicaInspector
from backend.modelica_toolchain import Toolchain
from tests.fake_omc import FakeOmc, small_library
from tests.fake_sources import PREASSEMBLED, make_sources

ALTERNATOR = "Dynawo.Machines.Alternator"


@pytest.fixture
def modelica(tmp_path):
    return make_sources(tmp_path / "src")


@pytest.fixture
def assembly():
    return Assembly("GenB", [Unit("gen", "Dynawo.Gen", "Dynawo.Gen_INIT"), Unit("reg", "Dynawo.Reg")],
                    [Connection("reg", "efdPu", "gen", "efdPu"), Connection("gen", "UPu", "reg", "UsPu")])


@pytest.fixture
def inspector():
    tools = Toolchain("/dyn", "/dyn/OpenModelica", "1.24.5", "/dyn/ddb")
    return ModelicaInspector(tools, ModelicaFolder("/dyn/ddb", "/dyn/ddb"), lambda _t: FakeOmc(small_library()))


def _messages(*args) -> list[str]:
    return [i.message for i in check_model(*args)]


def _names(content: str) -> list[str]:
    return [line.strip() for line in content.splitlines() if line.strip().endswith(".xml")]


# ── Tree ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("inside", ["", "dynawo", "dynawo/sources/Models/Modelica", "dynawo/sources/Models/Modelica/Dynawo/Machines",
                                    "dynawo/sources/Models/Modelica/PreassembledModels"])
def test_sources_are_found_from_any_folder_of_the_tree(modelica, tmp_path, inside):
    assert find_sources(str(tmp_path / "src" / inside)) == str(modelica)


def test_folder_that_is_not_in_sources(tmp_path):
    with pytest.raises(SourcesError, match="No Dynawo sources"):
        find_sources(str(tmp_path))


def test_version_of_the_sources(modelica, tmp_path):
    assert sources_version(str(modelica)) == "2.0.1"
    (tmp_path / "src" / "dynawo" / "CMakeLists.txt").unlink()
    assert sources_version(str(modelica)) is None


# ── CMakeLists ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,names", [
    ("GenB", ["Bus.xml", "GenA.xml", "GenB.xml", "GenC.xml", "Load.xml"]),
    ("Automaton", ["Automaton.xml", "Bus.xml", "GenA.xml", "GenC.xml", "Load.xml"]),
    ("Zone", ["Bus.xml", "GenA.xml", "GenC.xml", "Load.xml", "Zone.xml"]),
])
def test_model_is_listed_at_its_place(name, names):
    change = add_to_cmake(PREASSEMBLED, name)
    assert _names(change.content) == names
    assert change.content.splitlines()[change.line] == change.text == f"  {name}.xml"
    assert change.content.replace(f"  {name}.xml\n", "") == PREASSEMBLED  # nothing else changes


def test_in_a_list_out_of_order_the_closest_names_count():
    content = "set(MODELICA_PREASSEMBLED_MODELS\n  Load.xml\n  GenSync.xml\n  GenSyncB.xml\n  Bus.xml\n  )"
    assert _names(add_to_cmake(content, "GenSyncA").content) == [
        "Load.xml", "GenSync.xml", "GenSyncA.xml", "GenSyncB.xml", "Bus.xml"]


def test_model_already_listed_changes_nothing():
    change = add_to_cmake(PREASSEMBLED, "GenA")
    assert change.line is None and change.content == PREASSEMBLED


def test_end_of_lines_are_kept():
    change = add_to_cmake(PREASSEMBLED.replace("\n", "\r\n"), "GenB")
    assert "  GenB.xml\r\n" in change.content and change.content.replace("\r\n", "").count("\n") == 0


@pytest.mark.parametrize("content", ["", "set(OTHER a.xml)", "set(MODELICA_PREASSEMBLED_MODELS\n  A.xml B.xml\n  )",
                                     "set(MODELICA_PREASSEMBLED_MODELS\n  )"])
def test_list_that_is_not_as_expected_is_refused(content):
    with pytest.raises(SourcesError):
        add_to_cmake(content, "GenB")


FILES = "set(MODEL_FILES\n  package.mo # (the package)\n  A.mo\n  A.extvar\n  A_INIT.mo\n  C.mo\n  C.mandatoryParam\n  )\n"


@pytest.mark.parametrize("name,after", [
    ("A.mandatoryParam", "A.extvar"), ("A_INIT.mandatoryParam", "A_INIT.mo"), ("C.extvar", "C.mo"), ("B.mo", "A_INIT.mo"),
    ("D.mo", "C.mandatoryParam")])
def test_file_of_a_model_is_listed_with_its_others(name, after):
    content = add_to_list(FILES, "MODEL_FILES", name).content
    assert f"  {after}\n  {name}\n" in content and content.replace(f"  {name}\n", "") == FILES


@pytest.mark.parametrize("content,expected", [
    ("Sub\nA\nC\n", "Sub\nA\nB\nC\n"), ("Sub\nA", "Sub\nA\nB\n"), ("A\r\nC\r\n", "A\r\nB\r\nC\r\n")])
def test_model_is_added_to_the_order_of_its_package(content, expected):
    assert add_to_order(content, "B").content == expected


# ── XML ──────────────────────────────────────────────────────────────────────

def test_xml_has_the_licence_and_the_description(assembly):
    content = source_xml(assembly, "  Machine --\n with a regulator-- ", 2026)
    assert from_xml(content) == assembly
    comments = [c.text for c in etree.fromstring(content).getroottree().iter(etree.Comment)]
    assert comments == [" Machine - with a regulator "]
    assert b"Copyright (c) 2026, RTE" in content and content.index(b"Copyright") < content.index(b"<dyn:dynamicModels")
    assert b"<!-- " not in source_xml(assembly)


# ── Models ───────────────────────────────────────────────────────────────────

def test_model_complete_in_the_sources(modelica):
    assert check_model(str(modelica), ALTERNATOR, str(modelica / "Dynawo/Machines/Alternator.mo")) == []


@pytest.mark.parametrize("file,old,new,issue", [
    ("CMakeLists.txt", "  Alternator.extvar\n", "", "Alternator.extvar is not in Dynawo/Machines/CMakeLists.txt"),
    ("CMakeLists.txt", "  Alternator.mo\n", "  # Alternator.mo\n", "Alternator.mo is not in Dynawo/Machines/CMakeLists.txt"),
    ("package.order", "Alternator", "AlternatorOther", "Alternator is not in Dynawo/Machines/package.order"),
    ("../CMakeLists.txt", "Machines", "Others", "The folder Machines is not in Dynawo/CMakeLists.txt"),
])
def test_what_a_model_lacks_in_the_sources(modelica, file, old, new, issue):
    path = modelica / "Dynawo" / "Machines" / file
    path.write_text(path.read_text().replace(old, new))
    assert _messages(str(modelica), ALTERNATOR, None) == [issue]


def test_model_compared_with_the_one_of_the_page(modelica, tmp_path):
    (tmp_path / "Alternator.mo").write_text("model Alternator end Alternator;\r\n")  # only the ends of lines
    (tmp_path / "Alternator.extvar").write_text(
        '<external_variables xmlns="http://www.rte-france.com/dynawo"><variable id="a" type="discrete"/></external_variables>')
    (tmp_path / "Alternator.mandatoryParam").write_text("")
    assert _messages(str(modelica), ALTERNATOR, str(tmp_path / "Alternator.mo")) == [
        "Dynawo/Machines/Alternator.extvar is not the one read on this page",
        "Dynawo/Machines/Alternator.mandatoryParam is not in the sources"]


def test_files_that_say_the_same_are_not_told(modelica, tmp_path):
    def extvar(variables: str) -> str:
        return f'<external_variables xmlns="http://www.rte-france.com/dynawo">{variables}</external_variables>'
    (modelica / "Dynawo/Machines/Alternator.extvar").write_text(extvar('<variable id="a" type="continuous"/>'))
    for text, issues in (('<!-- note --><variable type="continuous" id="a"/>', 0), ('<variable type="discrete" id="a"/>', 1)):
        (tmp_path / "Alternator.extvar").write_text(extvar(text))
        assert len(check_model(str(modelica), ALTERNATOR, str(tmp_path / "Alternator.mo"))) == issues


def test_models_that_are_not_in_the_sources(modelica):
    assert _messages(str(modelica), "Dynawo.Machines.Mine", None) == ["Dynawo/Machines/Mine.mo is not in the sources"]
    assert "not in the Dynawo library" in _messages(str(modelica), "Mine", None)[0]
    assert check_model(str(modelica), "Modelica.Blocks.Sources.Ramp", None) == []


# ── Plan ─────────────────────────────────────────────────────────────────────

def _plan(modelica, assembly, inspector, description=""):
    return make_plan(str(modelica), assembly, description, inspector)


def test_plan_writes_nothing_and_is_then_applied(modelica, assembly, inspector):
    cmake = modelica / "PreassembledModels" / "CMakeLists.txt"
    os.chmod(cmake, 0o640)
    plan = _plan(modelica, assembly, inspector)
    assert plan.xml_state == "new" and sorted(os.listdir(modelica / "PreassembledModels")) == ["CMakeLists.txt"]
    assert "Dynawo/Gen.mo is not in the sources" in [i.message for i in plan.issues]
    assert [c["text"] for c in plan.to_dict()["cmake"] if c["added"]] == ["  GenB.xml"]

    assert apply_plan(plan, plan.token, False) == [plan.xml_path, plan.cmake_path]
    assert sorted(os.listdir(modelica / "PreassembledModels")) == ["CMakeLists.txt", "GenB.xml"]
    assert "GenB.xml" in cmake.read_text() and cmake.stat().st_mode & 0o777 == 0o640


def test_assembly_already_in_the_sources(modelica, assembly, inspector):
    plan = _plan(modelica, assembly, inspector)
    apply_plan(plan, plan.token, False)
    # Same connections, in another order and direction.
    assembly.connects = [Connection(*c.ends()[1], *c.ends()[0]) for c in reversed(assembly.connects)]
    again = _plan(modelica, assembly, inspector)
    assert (again.xml_state, again.cmake.line) == ("same", None) and apply_plan(again, again.token, False) == []


@pytest.mark.parametrize("content", [None, "not xml"])
def test_other_assembly_of_that_name_is_replaced_only_when_asked(modelica, assembly, inspector, content):
    path = modelica / "PreassembledModels" / "GenB.xml"
    path.write_bytes(source_xml(Assembly("GenB", assembly.units)) if content is None else content.encode())
    before = path.read_bytes()
    plan = _plan(modelica, assembly, inspector)
    with pytest.raises(SourcesConflict, match="already in the sources"):
        apply_plan(plan, plan.token, False)
    assert path.read_bytes() == before
    apply_plan(plan, plan.token, True)
    assert from_xml(path.read_bytes()) == assembly


def test_nothing_is_written_when_the_sources_changed_meanwhile(modelica, assembly, inspector):
    shown = _plan(modelica, assembly, inspector).token
    cmake = modelica / "PreassembledModels" / "CMakeLists.txt"
    cmake.write_text(PREASSEMBLED.replace("  Load.xml\n", ""))
    with pytest.raises(SourcesConflict, match="changed"):
        apply_plan(_plan(modelica, assembly, inspector), shown, True)
    assert not (modelica / "PreassembledModels" / "GenB.xml").exists()


def test_name_that_is_not_one(modelica, assembly, inspector):
    assembly.name = "../out"
    with pytest.raises(SourcesError, match="not a valid name"):
        _plan(modelica, assembly, inspector)


def test_folder_that_cannot_be_written(modelica, assembly, inspector, monkeypatch):
    plan = _plan(modelica, assembly, inspector)

    def fail(*_):
        raise OSError("read-only")
    monkeypatch.setattr("backend.dynawo_sources.os.replace", fail)
    with pytest.raises(SourcesError, match="cannot be written"):
        apply_plan(plan, plan.token, False)
    assert os.listdir(modelica / "PreassembledModels") == ["CMakeLists.txt"]


# ── Fixes ────────────────────────────────────────────────────────────────────

@pytest.fixture
def incomplete(modelica):
    """The sources with the models of the assembly, one of them not listed."""
    folder = modelica / "Dynawo"
    for file in ("BaseGen.mo", "Gen.mo", "Gen.extvar", "Gen.mandatoryParam", "Gen_INIT.mo", "Reg.mo"):
        (folder / file).write_text("")
    (folder / "CMakeLists.txt").write_text("set(MODEL_FILES\n  package.mo\n  BaseGen.mo\n  Gen.mo\n  Gen_INIT.mo\n  Reg.mo\n  )\n")
    (folder / "package.order").write_text("BaseGen\nGen\nReg\n")
    return folder


def test_lines_missing_are_proposed_and_made_when_chosen(modelica, incomplete, assembly, inspector):
    plan = _plan(modelica, assembly, inspector)
    fixes = {i["message"]: i["fix"] for i in plan.to_dict()["issues"]}
    extvar = fixes["Gen.extvar is not in Dynawo/CMakeLists.txt"]
    assert [c["text"] for c in extvar["lines"] if c["added"]] == ["  Gen.extvar"]
    assert fixes["Gen_INIT is not in Dynawo/package.order"]["path"] == str(incomplete / "package.order")

    written = apply_plan(plan, plan.token, False, [f["id"] for f in fixes.values() if f])
    assert written == [plan.xml_path, plan.cmake_path, str(incomplete / "CMakeLists.txt"), str(incomplete / "package.order")]
    assert (incomplete / "CMakeLists.txt").read_text() == (
        "set(MODEL_FILES\n  package.mo\n  BaseGen.mo\n  Gen.mo\n  Gen.extvar\n  Gen.mandatoryParam\n  Gen_INIT.mo\n  Reg.mo\n  )\n")
    assert (incomplete / "package.order").read_text() == "BaseGen\nGen\nGen_INIT\nReg\n"
    again = _plan(modelica, assembly, inspector)
    assert again.issues == [] and apply_plan(again, again.token, False) == []


def test_only_the_lines_chosen_are_added(modelica, incomplete, assembly, inspector):
    plan = _plan(modelica, assembly, inspector)
    apply_plan(plan, plan.token, False, [next(i for i in plan.fixes if i.endswith("Gen.extvar")), "unknown"])
    assert "Gen.mandatoryParam" not in (incomplete / "CMakeLists.txt").read_text()
    assert (incomplete / "package.order").read_text() == "BaseGen\nGen\nReg\n"


def test_list_that_is_not_as_expected_is_left_to_the_user(modelica, incomplete, assembly, inspector):
    (incomplete / "CMakeLists.txt").write_text("set(MODEL_FILES package.mo Gen.mo Gen_INIT.mo Reg.mo)\n")
    plan = _plan(modelica, assembly, inspector)
    fixes = {i["message"]: i["fix"] for i in plan.to_dict()["issues"]}
    assert fixes["Gen.extvar is not in Dynawo/CMakeLists.txt"] is None


def test_nothing_is_written_when_a_file_to_complete_changed(modelica, incomplete, assembly, inspector):
    shown = _plan(modelica, assembly, inspector).token
    (incomplete / "package.order").write_text("Gen\nReg\nOther\n")
    with pytest.raises(SourcesConflict):
        apply_plan(_plan(modelica, assembly, inspector), shown, False)
    assert not (modelica / "PreassembledModels" / "GenB.xml").exists()


# ── Copies ───────────────────────────────────────────────────────────────────

@pytest.fixture
def own_inspector(tmp_path):
    """The page reading a folder of the user: MyGen, extending Alternator, with its .extvar."""
    own = tmp_path / "own"
    own.mkdir()
    (own / "MyGen.mo").write_text("model MyGen\n  extends Dynawo.Machines.Alternator;\nend MyGen;\n")
    (own / "MyGen.extvar").write_text("<external_variables/>\n")
    models = {"MyGen": (str(own / "MyGen.mo"), [{"$kind": "extends", "baseClass": {
                  "name": ALTERNATOR, "restriction": "model", "elements": []}}]),
              ALTERNATOR: ("/dyn/ddb/Dynawo/Machines/Alternator.mo", [])}
    tools = Toolchain("/dyn", "/dyn/OpenModelica", "1.24.5", "/dyn/ddb")
    folder = ModelicaFolder(str(own), "/dyn/ddb", (str(own / "MyGen.mo"),))
    return ModelicaInspector(tools, folder, lambda _t: FakeOmc(models))


def test_own_model_is_copied_with_the_lines_it_needs(modelica, own_inspector):
    (modelica / "Dynawo" / "Machines" / "package.mo").write_text("")
    plan = make_plan(str(modelica), Assembly("MyAssembly", [Unit("gen", "MyGen")]), "", own_inspector)
    assert [(c.id, c.name) for c in plan.copies] == [("copy:MyGen", "Dynawo.Machines.MyGen")]
    assert plan.assembly.units == [Unit("gen", "Dynawo.Machines.MyGen")] and b'name="Dynawo.Machines.MyGen"' in plan.xml
    needs = {i.message: i.fix.needs for i in plan.issues if i.fix}
    assert needs == {"MyGen.mo is not in Dynawo/Machines/CMakeLists.txt": "copy:MyGen",
                     "MyGen.extvar is not in Dynawo/Machines/CMakeLists.txt": "copy:MyGen",
                     "MyGen is not in Dynawo/Machines/package.order": "copy:MyGen"}

    apply_plan(plan, plan.token, False, list(plan.fixes), ["copy:MyGen"])
    machines = modelica / "Dynawo" / "Machines"
    assert (machines / "MyGen.mo").read_text().startswith("within Dynawo.Machines;")
    assert "  MyGen.mo\n  MyGen.extvar\n" in (machines / "CMakeLists.txt").read_text()
    assert (machines / "package.order").read_text() == "Alternator\nMyGen\n"
    again = make_plan(str(modelica), Assembly("MyAssembly", [Unit("gen", "MyGen")]), "", own_inspector)
    assert (again.copies, again.issues, again.xml_state) == ([], [], "same")


def test_copy_refused_takes_its_lines_with_it(modelica, own_inspector):
    (modelica / "Dynawo" / "Machines" / "package.mo").write_text("")
    plan = make_plan(str(modelica), Assembly("MyAssembly", [Unit("gen", "MyGen")]), "", own_inspector)
    written = apply_plan(plan, plan.token, False, list(plan.fixes), [])
    assert written == [plan.xml_path, plan.cmake_path] and not (modelica / "Dynawo/Machines/MyGen.mo").exists()


def test_own_model_without_package_cannot_be_added(modelica, own_inspector):
    plan = make_plan(str(modelica), Assembly("MyAssembly", [Unit("gen", "MyGen")]), "", own_inspector)
    assert [(c.name, c.files) for c in plan.copies] == [(None, ())] and plan.packages == ["Dynawo"]
    with pytest.raises(SourcesError, match="Choose the package"):
        apply_plan(plan, plan.token, False, [], ["copy:MyGen"])
    chosen = make_plan(str(modelica), Assembly("MyAssembly", [Unit("gen", "MyGen")]), "", own_inspector,
                       {"MyGen": "Dynawo"})
    assert chosen.copies[0].name == "Dynawo.MyGen"


def test_nothing_is_written_when_a_file_copied_changed(modelica, own_inspector):
    (modelica / "Dynawo" / "Machines" / "package.mo").write_text("")
    shown = make_plan(str(modelica), Assembly("MyAssembly", [Unit("gen", "MyGen")]), "", own_inspector).token
    (modelica / "Dynawo" / "Machines" / "MyGen.extvar").write_text("<external_variables/>\n")
    with pytest.raises(SourcesConflict):
        plan = make_plan(str(modelica), Assembly("MyAssembly", [Unit("gen", "MyGen")]), "", own_inspector)
        apply_plan(plan, shown, False, [], ["copy:MyGen"])
    assert not (modelica / "Dynawo/Machines/MyGen.mo").exists()


def test_sources_of_a_dynawo_built_in_them(modelica, tmp_path):
    deploy = tmp_path / "src" / "deploy" / "gcc11" / "shared" / "dynawo"
    deploy.mkdir(parents=True)
    assert sources_of(str(deploy / "dynawo.sh")) is None  # not a clone: may be beside another tree
    (tmp_path / "src" / ".git").mkdir()
    assert sources_of(str(deploy / "dynawo.sh")) == str(modelica)


@pytest.mark.parametrize("file,what", [("Dynawo/package.mo", "a Modelica library"), ("dynawo.sh", "an installed Dynawo")])
def test_folder_that_is_a_library_or_an_installed_dynawo(tmp_path, file, what):
    (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / file).write_text("")
    with pytest.raises(SourcesError, match=f"is {what}"):
        find_sources(str(tmp_path))


@pytest.mark.parametrize("host,path,expected", [
    ("C:\\Users\\me\\work", "/data/work/dynawo", "C:\\Users\\me\\work\\dynawo"),
    ("/home/me/work", "/data/work/dynawo/sub", "/home/me/work/dynawo/sub"),
    ("/home/me/work", "/data/work", "/home/me/work"),
    ("/home/me/work", "/data/workshop/dynawo", "/data/workshop/dynawo"),
    ("", "/data/work/dynawo", "/data/work/dynawo"),
])
def test_paths_of_the_work_folder_as_the_host_sees_them(monkeypatch, host, path, expected):
    monkeypatch.setenv("GUI_WORK_DIR", "/data/work")
    monkeypatch.setenv("HOST_WORK_DIR", host)
    assert host_path(path) == expected
