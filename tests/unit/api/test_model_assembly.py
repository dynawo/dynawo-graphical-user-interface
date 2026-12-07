#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of the /api/model-assembly routes, with a fake OMC."""

import hashlib
import threading
import time

import pytest

from backend.modelica_toolchain import Toolchain
from backend.saved_models import read_model
from tests.fake_compiler import make_fake_compiler
from tests.fake_omc import FakeOmc, small_library
from tests.fake_sources import make_sources

UNITS = [{"id": "gen", "model": "Dynawo.Gen", "init": "Dynawo.Gen_INIT"},
         {"id": "reg", "model": "Dynawo.Reg", "init": "Dynawo.Reg_INIT"}]
CONNECT = {"id1": "reg", "var1": "efdPu", "id2": "gen", "var2": "efdPu"}


@pytest.fixture
def dynawo(client, session_store, tmp_path, monkeypatch):
    """A selected Dynawo whose OMC is fake; returns the OMC processes started."""
    started = []
    library = tmp_path / "dynawo" / "ddb"
    (library / "Dynawo").mkdir(parents=True)
    (library / "Dynawo" / "package.mo").write_text("")
    (library / "Taken.desc.xml").write_text("<model/>")
    tools = Toolchain(str(library.parent), str(library.parent / "OpenModelica"), "1.24.5", str(library))
    monkeypatch.setattr("api.routers.model_assembly.toolchain", lambda exe: tools)

    models = {name: (str(library / "Dynawo" / file), elements)
              for name, (file, elements) in small_library().items()}

    def start(_tools):
        started.append(FakeOmc(models, partial={"Dynawo.BaseGen"}))
        return started[-1]
    monkeypatch.setattr("backend.modelica_inspector.OmcSession", start)
    client.get("/api/health")
    client.get("/api/model-assembly/availability")
    session = next(iter(session_store._sessions.values()))
    session.dynawo_executable = str(library.parent / "dynawo.sh")
    session.started = started
    session.library = library / "Dynawo"
    return session


def test_without_dynawo_the_reason_is_given(client):
    answer = client.get("/api/model-assembly/availability").json()
    assert answer["can_read"] is False and "No Dynawo selected" in answer["read_problems"][0]
    assert client.get("/api/model-assembly/models").status_code == 400


def test_dynawo_that_cannot_read_models(client, dynawo, monkeypatch):
    tools = Toolchain("/d", "/d/OM", None, "/d/ddb", ("no OMC",))
    monkeypatch.setattr("api.routers.model_assembly.toolchain", lambda exe: tools)
    response = client.get("/api/model-assembly/models")
    assert (response.status_code, response.json()["detail"]) == (400, "no OMC")


def test_models_of_the_folder(client, dynawo):
    answer = client.get("/api/model-assembly/models").json()
    assert [m["name"] for m in answer["models"]] == ["Dynawo.Gen", "Dynawo.Reg"]
    assert answer["default"] is True and answer["problems"] == []


def test_model_and_its_init(client, dynawo):
    model = client.get("/api/model-assembly/model", params={"name": "Dynawo.Gen"}).json()
    assert "terminal" in [c["name"] for c in model["connectors"]]
    candidates = client.get("/api/model-assembly/init-candidates", params={"name": "Dynawo.Gen"}).json()["candidates"]
    assert candidates[0]["name"] == "Dynawo.Gen_INIT"
    assert client.get("/api/model-assembly/model", params={"name": "quit()"}).status_code == 422


def test_draft_is_kept_in_the_session(client):
    assert client.get("/api/model-assembly/draft").json() is None
    draft = {"name": "New", "units": UNITS, "choices": {"gen.efdPu": "reg.efdPu", "reg.UsPu": None},
             "init_choices": {}, "manual": [CONNECT], "init_manual": [], "saved": None}
    client.put("/api/model-assembly/draft", json=draft)
    assert client.get("/api/model-assembly/draft").json() == draft


def test_suggestions_give_the_state_of_the_inputs(client, dynawo):
    variables = [{"id": "UsPu", "type": "continuous"}, {"id": "UsRefPu", "type": "continuous", "optional": True}]
    client.put("/api/model-assembly/files/extvar", json={"name": "Dynawo.Reg", "variables": variables, "token": None})
    answer = client.post("/api/model-assembly/suggestions", json={"units": UNITS}).json()
    states = {(s["unit"], s["connector"]["name"]): s["state"] for s in answer["connect"]}
    assert (states["reg", "UsPu"], states["reg", "UsRefPu"]) == ("to_connect", "optional")
    assert (states["gen", "efdPu"], states["gen", "terminal"]) == ("no_extvar", None)


def test_suggestions_for_several_models(client, dynawo):
    answer = client.post("/api/model-assembly/suggestions", json={"units": UNITS}).json()
    proposed = {(s["unit"], s["connector"]["name"]): s["proposed"] and (s["proposed"]["unit"], s["proposed"]["variable"])
                for s in answer["connect"]}
    assert proposed[("gen", "efdPu")] == ("reg", "efdPu")
    assert proposed[("reg", "UsPu")] == ("gen", "UStatorPu")
    assert [s["proposed"]["variable"] for s in answer["init_connect"]] == ["Efd0Pu"]
    assert answer["unreadable"] == []


def test_check_and_xml(client, dynawo):
    body = {"name": "MyGenerator", "units": UNITS, "connects": [CONNECT], "init_connects": []}
    answer = client.post("/api/model-assembly/check", json=body).json()
    assert answer["issues"] == []
    assert {"connected", "no_extvar"} == {i["state"] for i in answer["inputs"]}
    xml = client.post("/api/model-assembly/xml", json=body)
    assert xml.status_code == 200 and b'id="MyGenerator"' in xml.content


def test_xml_is_refused_while_there_are_errors(client, dynawo):
    body = {"name": "Bad name", "units": UNITS}
    response = client.post("/api/model-assembly/xml", json=body)
    assert response.status_code == 422 and "Bad name" in response.json()["detail"]["message"]


def test_name_of_an_existing_library(client, dynawo):
    issues = client.post("/api/model-assembly/check", json={"name": "Taken", "units": UNITS}).json()["issues"]
    assert [i["level"] for i in issues] == ["error"]


def test_name_of_the_library(client, dynawo):
    issues = client.post("/api/model-assembly/check", json={"name": "Modelica", "units": UNITS}).json()["issues"]
    assert [i["level"] for i in issues] == ["error"]


def test_another_folder_is_read(client, dynawo, tmp_path):
    own = tmp_path / "own"
    own.mkdir()
    (own / "Mine.mo").write_text("model Mine end Mine;")
    answer = client.put("/api/model-assembly/folder", json={"folder": str(own)}).json()
    assert (answer["folder"], answer["default"]) == (str(own), False)
    assert client.put("/api/model-assembly/folder", json={}).json()["default"] is True
    assert client.put("/api/model-assembly/folder", json={"folder": "/nowhere"}).status_code == 422


def test_copy_of_the_library_is_read(client, dynawo, tmp_path):
    body = {"parent": str(tmp_path), "name": "my_library"}
    answer = client.post("/api/model-assembly/copy-library", json=body).json()
    assert (answer["folder"], answer["default"]) == (str(tmp_path / "my_library"), False)
    assert (tmp_path / "my_library" / "Dynawo" / "package.mo").exists()
    assert client.post("/api/model-assembly/copy-library", json=body).status_code == 422


def test_parameters_to_give(client, dynawo):
    units = [*UNITS, {"id": "ghost", "model": "Dynawo.Ghost"}]
    answer = client.post("/api/model-assembly/parameters", json={"units": units}).json()["units"]
    assert {u["unit"]: [p["name"] for p in u["parameters"]] for u in answer} == {
        "gen": ["gen_SNom"], "reg": ["reg_Gain"], "ghost": []}
    assert answer[2]["error"]


def test_ids_and_usability_follow_what_powsybl_uses(client, dynawo, monkeypatch):
    interfaces = {"Machine": {"variables": ["generator_terminal", "generator_UPu", "generator_switchOffSignal1"],
                              "parameters": ["generator_SNom"]}}
    monkeypatch.setattr("api.routers.model_assembly.powsybl_interfaces", lambda session: interfaces)
    ids = client.post("/api/model-assembly/ids", json={"models": ["Dynawo.Gen", "Dynawo.Reg"]}).json()["ids"]
    assert ids == ["generator", "reg"]
    check = lambda units: client.post("/api/model-assembly/check", json={"name": "X", "units": units}).json()["usability"]
    assert check(UNITS)["renames"] == {"gen": "generator"}
    assert check([{**UNITS[0], "id": "generator"}, UNITS[1]])["categories"] == ["Machine"]


def test_usability_is_not_given_when_not_known(client, dynawo):
    assert client.post("/api/model-assembly/check", json={"name": "X", "units": UNITS}).json()["usability"] is None


def test_reload_starts_a_new_omc(client, dynawo):
    client.get("/api/model-assembly/models")
    assert client.post("/api/model-assembly/reload").status_code == 200
    assert [o.closed for o in dynawo.started] == [True, False]


def test_changing_dynawo_stops_omc(client, dynawo):
    client.get("/api/model-assembly/models")
    dynawo.dynawo_executable = "/other/dynawo.sh"
    assert dynawo.started[0].closed and dynawo.modelica_inspector is None


def test_deleting_the_session_or_staying_idle_stops_omc(client, dynawo, session_store):
    client.get("/api/model-assembly/models")
    session_store.stop_idle_modelica(60)
    assert not dynawo.started[0].closed
    session_store.stop_idle_modelica(-1)
    assert dynawo.started[0].closed
    client.get("/api/model-assembly/models")
    session_store.delete(dynawo.session_id)
    assert dynawo.started[1].closed


def test_ids(client, dynawo):
    assert client.post("/api/model-assembly/ids", json={"models": ["A.Gov", "A.Gov"]}).json() == {"ids": ["gov", "gov2"]}


# ── Files of the models ──────────────────────────────────────────────────────

def test_state_of_the_files_of_an_assembly(client, dynawo):
    files = client.post("/api/model-assembly/files", json={"units": UNITS}).json()["files"]
    assert {f["name"]: (f["extvar"], f["mandatory"]) for f in files} == {
        "Dynawo.Gen": ("missing", "missing"), "Dynawo.Gen_INIT": (None, "missing"),
        "Dynawo.Reg": ("missing", "missing"), "Dynawo.Reg_INIT": (None, "missing")}
    assert files[0]["undeclared"] == ["efdPu", "terminal", "switchOffSignal1"]
    assert files[0]["parameters"] == ["SNom", "Efd0Pu"] and files[1]["undeclared"] == []


def test_variable_declared_but_no_longer_in_the_model(client, dynawo):
    (dynawo.library / "Reg.extvar").write_text(
        '<external_variables xmlns="http://www.rte-france.com/dynawo"><variable id="old" type="continuous"/></external_variables>')
    files = client.post("/api/model-assembly/files", json={"units": UNITS}).json()["files"]
    assert {f["name"]: f["unknown"] for f in files}["Dynawo.Reg"] == ["old"]


def test_reading_the_files_writes_nothing(client, dynawo):
    client.post("/api/model-assembly/files", json={"units": UNITS})
    client.get("/api/model-assembly/files", params={"name": "Dynawo.Reg"})
    assert [p.name for p in dynawo.library.iterdir()] == ["package.mo"]


def test_mandatory_file_written_then_up_to_date(client, dynawo):
    answer = client.put("/api/model-assembly/files/mandatory", json={"name": "Dynawo.Reg", "token": None})
    assert answer.status_code == 200 and answer.json()["mandatory"]["state"] == "ok"
    assert (dynawo.library / "Reg.mandatoryParam").exists()
    again = client.put("/api/model-assembly/files/mandatory", json={"name": "Dynawo.Reg", "token": None})
    assert again.status_code == 409


def test_extvar_written_then_used_by_the_suggestions(client, dynawo):
    variables = [{"id": "UsPu", "type": "continuous"}, {"id": "UsRefPu", "type": "continuous", "optional": True},
                 {"id": "switchOffSignal1", "type": "discrete", "default": "false"}]
    body = {"name": "Dynawo.Reg", "variables": variables, "token": None}
    assert client.put("/api/model-assembly/files/extvar", json=body).json()["extvar"]["state"] == "ok"
    inputs = client.post("/api/model-assembly/check", json={"name": "X", "units": UNITS}).json()["inputs"]
    assert {i["variable"]: i["state"] for i in inputs if i["unit"] == "reg"} == {
        "UsPu": "to_connect", "UsRefPu": "optional", "switchOffSignal1": "default"}


def test_wrong_extvar_is_refused(client, dynawo):
    body = {"name": "Dynawo.Reg", "variables": [{"id": "nope", "type": "continuous"}], "token": None}
    response = client.put("/api/model-assembly/files/extvar", json=body)
    assert response.status_code == 422 and "not a variable" in response.json()["detail"]


def test_files_of_an_unknown_model(client, dynawo):
    assert client.get("/api/model-assembly/files", params={"name": "../../etc/passwd"}).status_code == 422
    body = {"name": "../../etc/passwd", "token": None}
    assert client.put("/api/model-assembly/files/mandatory", json=body).status_code == 422


# ── Compilation ──────────────────────────────────────────────────────────────

def _save_body(name="New", saved=None, **options) -> dict:
    draft = {"name": name, "units": UNITS, "saved": saved}
    return {"name": name, "units": UNITS, "connects": [CONNECT], "draft": draft, **options}


def _compile(client, name="New", **options):
    return client.post("/api/model-assembly/compile", json=_save_body(name, **options))


def _state(client) -> dict:
    return client.get("/api/model-assembly/compile").json()


def _result(client) -> dict:
    end = time.monotonic() + 10
    while _state(client)["state"] == "running":
        assert time.monotonic() < end
        time.sleep(0.05)
    return _state(client)


def test_compiled_model_is_added_then_replaced_after_confirmation(client, dynawo):
    make_fake_compiler(dynawo.library.parent.parent)
    assert _state(client) is None
    assert _compile(client).json()["state"] == "running"
    result = _result(client)
    assert (result["name"], result["state"], result["dynawo"]) == ("New", "succeeded", str(dynawo.library.parent.parent))
    assert (dynawo.library.parent / "New.desc.xml").exists()
    assert "omcDynawo" in client.get("/api/model-assembly/compile/log").text

    refused = _compile(client, saved="New")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "exists")
    assert _compile(client, replace=True).status_code == 200
    assert _result(client)["state"] == "succeeded"


def test_files_are_read_again_before_compiling(client, dynawo):
    make_fake_compiler(dynawo.library.parent.parent)
    client.get("/api/model-assembly/models")
    _compile(client)
    assert len(dynawo.started) == 2 and dynawo.started[0].closed
    _result(client)


def test_assembly_with_errors_is_not_compiled(client, dynawo):
    assert _compile(client, name="Bad name").status_code == 422
    assert _compile(client, name="Taken", replace=True).status_code == 422
    assert _state(client) is None


def test_dynawo_that_cannot_compile(client, dynawo, monkeypatch):
    tools = Toolchain("/d", "/d/OM", "1.24.5", str(dynawo.library.parent), (), ("g++ is not installed",))
    monkeypatch.setattr("api.routers.model_assembly.toolchain", lambda exe: tools)
    response = _compile(client)
    assert (response.status_code, response.json()["detail"]) == (400, "g++ is not installed")


def test_one_compilation_at_a_time_and_cancel(client, dynawo):
    make_fake_compiler(dynawo.library.parent.parent, "exec sleep 60")
    _compile(client)
    second = _compile(client, name="Other")
    assert (second.status_code, second.json()["detail"]["code"]) == (409, "running")
    assert client.post("/api/model-assembly/compile/cancel").json()["state"] == "cancelled"
    make_fake_compiler(dynawo.library.parent.parent)
    assert _compile(client, name="Other").status_code == 200
    assert _result(client)["state"] == "succeeded"


def test_too_many_compilations_on_the_server(client, dynawo, monkeypatch):
    monkeypatch.setattr("api.routers.model_assembly._compilation_slots", threading.Semaphore(0))
    assert _compile(client).status_code == 503


def test_closing_the_session_stops_its_compilation(client, dynawo, session_store):
    make_fake_compiler(dynawo.library.parent.parent, "exec sleep 60")
    _compile(client)
    compilation = dynawo.compilation
    session_store.delete(dynawo.session_id)
    compilation.join(10)
    assert compilation.state == "cancelled"


# ── Saved models ─────────────────────────────────────────────────────────────

@pytest.fixture
def saved_dir(tmp_path):
    return tmp_path / "assembled_models"


def test_save_then_replace_after_confirmation(client, dynawo, saved_dir):
    save = lambda **options: client.post("/api/model-assembly/save", json=_save_body(**options))
    assert save().json() == {"name": "New", "folder": str(saved_dir / "New")}
    assert (saved_dir / "New" / "New.xml").exists()
    assert save().json()["detail"]["code"] == "exists"
    assert save(saved="New").status_code == 200 and save(replace=True).status_code == 200


def test_name_that_cannot_be_saved(client, dynawo, saved_dir):
    assert client.post("/api/model-assembly/save", json=_save_body("../out")).status_code == 422
    assert not saved_dir.exists()


def test_compiling_saves_the_model_and_records_the_dynawo(client, dynawo, saved_dir):
    make_fake_compiler(dynawo.library.parent.parent)
    _compile(client)
    assert _result(client)["message"] is None
    model = read_model("New")
    assert [c["dynawo"] for c in model["compiled"]] == [str(dynawo.library.parent.parent)]
    assert model["draft"]["saved"] == "New"


def test_compilation_that_fails_leaves_the_assembly_saved(client, dynawo, saved_dir):
    make_fake_compiler(dynawo.library.parent.parent, "exit 1")
    _compile(client)
    assert _result(client)["state"] == "failed"
    assert read_model("New")["compiled"] == []


def test_compiling_over_another_saved_model_asks_first(client, dynawo, saved_dir):
    client.post("/api/model-assembly/save", json=_save_body())
    assert _compile(client).json()["detail"]["code"] == "exists"
    assert _state(client) is None


def _saved(client) -> dict:
    return {m["name"]: m["state"] for m in client.get("/api/model-assembly/saved").json()["models"]}


def test_list_of_saved_models(client, dynawo, saved_dir):
    assert _saved(client) == {}
    make_fake_compiler(dynawo.library.parent.parent)
    client.post("/api/model-assembly/save", json=_save_body("Draft"))
    _compile(client)
    _result(client)
    assert _saved(client) == {"Draft": "never", "New": "compiled"}


def test_saved_model_is_opened_as_it_was_saved(client, dynawo, saved_dir):
    """The connection proposed for reg.UsPu was not saved: it stays open."""
    client.post("/api/model-assembly/save", json=_save_body())
    answer = client.post("/api/model-assembly/saved/New/open").json()
    draft = answer["draft"]
    assert (draft["name"], draft["saved"], answer["default"], answer["note"]) == ("New", "New", True, None)
    assert draft["choices"]["reg.UsPu"] is None and "gen.efdPu" not in draft["choices"]
    assert client.get("/api/model-assembly/draft").json() == draft


def test_open_reads_the_folder_of_the_model(client, dynawo, saved_dir, tmp_path):
    own = tmp_path / "own"
    own.mkdir()
    (own / "Mine.mo").write_text("model Mine end Mine;")
    client.put("/api/model-assembly/folder", json={"folder": str(own)})
    client.post("/api/model-assembly/save", json=_save_body())
    client.put("/api/model-assembly/folder", json={})
    assert client.post("/api/model-assembly/saved/New/open").json()["folder"] == str(own)

    (own / "Mine.mo").unlink()
    own.rmdir()
    answer = client.post("/api/model-assembly/saved/New/open").json()
    assert answer["default"] is True and "no longer exists" in answer["note"]

    kept = saved_dir / "New" / "sources"
    kept.mkdir()
    (kept / "Mine.mo").write_text("model Mine end Mine;")
    assert client.post("/api/model-assembly/saved/New/open").json()["folder"] == str(kept)


def test_open_with_a_model_that_cannot_be_read_keeps_the_choices(client, dynawo, saved_dir):
    body = _save_body()
    body["units"] = body["draft"]["units"] = [*UNITS, {"id": "ghost", "model": "Dynawo.Ghost"}]
    body["draft"]["choices"] = {"ghost.x": "gen.UPu"}
    client.post("/api/model-assembly/save", json=body)
    assert client.post("/api/model-assembly/saved/New/open").json()["draft"]["choices"] == {"ghost.x": "gen.UPu"}


def test_saved_model_that_cannot_be_opened(client, dynawo, saved_dir):
    assert client.post("/api/model-assembly/saved/Nope/open").status_code == 404
    client.post("/api/model-assembly/save", json=_save_body())
    (saved_dir / "New" / "New.xml").write_text("not xml")
    assert client.post("/api/model-assembly/saved/New/open").status_code == 422


def test_delete_a_saved_model(client, dynawo, saved_dir):
    make_fake_compiler(dynawo.library.parent.parent)
    for from_dynawo in (False, True):
        _compile(client, replace=True)
        _result(client)
        client.post("/api/model-assembly/saved/New/open")
        answer = client.delete("/api/model-assembly/saved/New", params={"from_dynawo": from_dynawo})
        assert answer.json() == {"models": []} and (dynawo.library.parent / "New.so").exists() is not from_dynawo
        assert client.get("/api/model-assembly/draft").json()["saved"] is None
    assert client.delete("/api/model-assembly/saved/New").status_code == 404


def test_model_being_compiled_is_not_deleted(client, dynawo, saved_dir):
    make_fake_compiler(dynawo.library.parent.parent, "exec sleep 60")
    _compile(client)
    assert client.delete("/api/model-assembly/saved/New").status_code == 409
    client.post("/api/model-assembly/compile/cancel")
    assert client.delete("/api/model-assembly/saved/New").status_code == 200


# ── Opening a file ───────────────────────────────────────────────────────────

def _write_xml(path, *names: str, extra: str = "") -> str:
    models = "".join(f'''<dyn:modelicaModel id="{name}"{extra}>
      <dyn:unitDynamicModel id="gen" name="Dynawo.Gen" initName="Dynawo.Gen_INIT"/>
      <dyn:unitDynamicModel id="reg" name="Dynawo.Reg"/>
      <dyn:connect id1="reg" var1="efdPu" id2="gen" var2="efdPu"/></dyn:modelicaModel>''' for name in names)
    path.write_text(f'<dyn:dynamicModelsArchitecture xmlns:dyn="http://www.rte-france.com/dynawo">{models}'
                    '</dyn:dynamicModelsArchitecture>')
    return str(path)


def _open_xml(client, path: str, name: str | None = None):
    return client.post("/api/model-assembly/open-xml", json={"path": path, "name": name})


def test_file_is_opened_with_its_connections_and_a_free_name(client, dynawo, tmp_path):
    answer = _open_xml(client, _write_xml(tmp_path / "Taken.xml", "Taken")).json()
    draft = answer["draft"]
    assert (draft["name"], draft["saved"], answer["left_out"]) == ("Taken_2", None, [])
    assert [u["init"] for u in draft["units"]] == ["Dynawo.Gen_INIT", None]
    assert draft["choices"]["reg.UsPu"] is None and draft["manual"] == []
    assert client.get("/api/model-assembly/draft").json() == draft


def test_what_a_file_loses_is_told(client, dynawo, tmp_path):
    answer = _open_xml(client, _write_xml(tmp_path / "a.xml", "A", extra=' useAliasing="false"')).json()
    assert "useAliasing" in answer["left_out"][0]


def test_file_with_several_models(client, dynawo, tmp_path):
    path = _write_xml(tmp_path / "a.xml", "A", "B")
    answer = _open_xml(client, path).json()
    assert (answer["models"], answer["draft"]) == (["A", "B"], None)
    assert client.get("/api/model-assembly/draft").json() is None
    assert _open_xml(client, path, "B").json()["draft"]["name"] == "B"


def test_file_with_a_model_that_is_not_in_the_folder(client, dynawo, tmp_path):
    path = tmp_path / "a.xml"
    path.write_text(open(_write_xml(path, "A")).read().replace("Dynawo.Reg", "Dynawo.Ghost"))
    draft = _open_xml(client, str(path)).json()["draft"]
    assert [u["model"] for u in draft["units"]] == ["Dynawo.Gen", "Dynawo.Ghost"]
    assert draft["manual"] == [CONNECT]


@pytest.mark.parametrize("content", [None, "not xml", "<a/>"])
def test_file_that_cannot_be_opened(client, dynawo, tmp_path, content):
    if content is not None:
        (tmp_path / "a.xml").write_text(content)
    response = _open_xml(client, str(tmp_path / "a.xml"))
    assert response.status_code == 422 and "a.xml cannot be opened" in response.json()["detail"]
    assert _open_xml(client, str(tmp_path)).status_code == 422


def test_file_too_big(client, dynawo, tmp_path, monkeypatch):
    monkeypatch.setattr("api.routers.model_assembly._MAX_XML_SIZE", 10)
    assert "too big" in _open_xml(client, _write_xml(tmp_path / "a.xml", "A")).json()["detail"]


def _xml_folder(client, path):
    return client.post("/api/model-assembly/xml-folder", json={"path": str(path)})


def test_assemblies_of_a_folder(client, dynawo, tmp_path):
    folder = tmp_path / "xml"
    (folder / "sub").mkdir(parents=True)
    _write_xml(folder / "b.xml", "B1", "B2")
    _write_xml(folder / "A.dyd", "Taken")
    _write_xml(folder / "sub" / "c.xml", "C")
    (folder / "jobs.xml").write_text("<jobs/>")
    (folder / "Lib.desc.xml").write_text("<model/>")
    (folder / "notes.txt").write_text("")
    answer = _xml_folder(client, folder).json()
    assert [(m["name"], m["in_dynawo"]) for m in answer["models"]] == [("Taken", True), ("B1", False), ("B2", False)]
    assert answer["models"][0]["models"] == ["Dynawo.Gen", "Dynawo.Reg"] and answer["models"][0]["connections"] == 1
    assert answer["ignored"] == ["jobs.xml"]
    assert _open_xml(client, answer["models"][2]["path"], "B2").json()["draft"]["name"] == "B2"


def test_folder_that_cannot_be_listed(client, dynawo, tmp_path, monkeypatch):
    assert _xml_folder(client, tmp_path / "none").status_code == 422
    monkeypatch.setattr("api.routers.model_assembly._MAX_XML_FILES", 0)
    _write_xml(tmp_path / "a.xml", "A")
    assert "too many" in _xml_folder(client, tmp_path).json()["detail"]


# ── Dynawo sources ───────────────────────────────────────────────────────────

def _sources(client, action: str, path, name="New", **options):
    body = {"name": name, "units": UNITS, "connects": [CONNECT], "path": str(path), **options}
    return client.post(f"/api/model-assembly/sources/{action}", json=body)


def test_assembly_is_added_to_the_sources_after_its_plan(client, dynawo, tmp_path):
    modelica = make_sources(tmp_path / "dynawo-src")
    plan = _sources(client, "plan", tmp_path / "dynawo-src", "Taken").json()  # a name of the Dynawo, not of the sources
    assert plan["xml_state"] == "new" and [c["text"] for c in plan["cmake"] if c["added"]] == ["  Taken.xml"]
    assert not (modelica / "PreassembledModels" / "Taken.xml").exists()
    assert {"message": "Dynawo/Gen.mo is not in the sources", "fix": None} in plan["issues"]

    assert _sources(client, "add", modelica, "Taken", token="other").status_code == 409
    written = _sources(client, "add", modelica, "Taken", token=plan["token"]).json()["written"]
    assert written == [plan["xml_path"], plan["cmake_path"]]
    assert "  Taken.xml\n" in (modelica / "PreassembledModels" / "CMakeLists.txt").read_text()


def test_sources_that_are_not_some(client, dynawo, tmp_path):
    response = _sources(client, "plan", tmp_path)
    assert response.status_code == 422 and "No Dynawo sources" in response.json()["detail"]


def test_assembly_with_errors_is_not_added_to_the_sources(client, dynawo, tmp_path):
    make_sources(tmp_path / "src")
    for name in ("Bad name", "../out", "Modelica"):
        assert _sources(client, "add", tmp_path / "src", name).status_code == 422


def _remembered(client):
    return client.get("/api/model-assembly/availability").json()["sources"]


def test_sources_are_remembered_only_when_chosen_or_added_to(client, dynawo, tmp_path):
    modelica = make_sources(tmp_path / "src")
    # Opened on them, not chosen: the window may have started on the last folder of the browser.
    assert _sources(client, "plan", modelica).status_code == 200 and _remembered(client) is None
    _sources(client, "plan", modelica, remember=True)
    assert _remembered(client) == {"modelica": str(modelica), "built": False}

    answer = client.delete("/api/model-assembly/sources/remembered").json()
    assert answer["sources"] is None and _remembered(client) is None
    plan = _sources(client, "plan", modelica).json()
    _sources(client, "add", modelica, token=plan["token"])
    assert _remembered(client)["modelica"] == str(modelica)


def test_sources_moved_since_are_no_longer_given(client, dynawo, tmp_path):
    modelica = make_sources(tmp_path / "src")
    _sources(client, "plan", modelica, remember=True)
    (tmp_path / "src").rename(tmp_path / "moved")
    assert _remembered(client) is None


def test_files_written_on_the_page_are_remembered(client, dynawo):
    from backend.user_config import get_written_files
    client.put("/api/model-assembly/files/mandatory", json={"name": "Dynawo.Gen", "token": None})
    written = dynawo.library / "Gen.mandatoryParam"
    assert get_written_files() == {str(written.resolve()): hashlib.sha256(written.read_bytes()).hexdigest()}


def test_check_in_the_sources_writes_nothing_there(client, dynawo, tmp_path):
    modelica = make_sources(tmp_path / "src")
    before = sorted(str(p) for p in modelica.rglob("*"))
    answer = _sources(client, "check", modelica)
    assert answer.status_code == 200 and isinstance(answer.json()["problems"], list)
    assert sorted(str(p) for p in modelica.rglob("*")) == before
