#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

import io
import zipfile

import pytest

PAR = "macro_and_sets.par"


@pytest.fixture
def case(upload):
    """A session holding the .dyd and the .par its models use."""
    upload("dyd/macro_and_sets.dyd", "par/macro_and_sets.par")


def _value(client, model_id: str, name: str) -> str:
    pars = client.get(f"/api/parameters/model/{model_id}").json()["pars"]
    return next(p["value"] for p in pars if p["name"] == name)


def test_every_model_is_listed_even_without_static_id(case, client):
    models = {m["dyn_id"]: m for m in client.get("/api/parameters/models").json()}

    assert set(models) == {"GEN1", "GEN1_BIS", "GEN2", "LOAD1", "OMEGA_REF"}
    assert models["OMEGA_REF"]["static_id"] == ""


def test_model_parameters_show_who_else_an_edit_affects(case, client):
    gen1 = client.get("/api/parameters/model/GEN1").json()

    assert gen1["siblings"] == ["GEN1_BIS"]                  # same <set>
    assert gen1["macro_id"] == "MACRO_GEN"
    assert gen1["macro_siblings"] == ["GEN2"]                # same macro only
    pars = {p["name"]: p for p in gen1["pars"]}
    assert pars["generator_SNom"]["value"] == "2000"
    assert pars["generator_H"]["shared"] is True


def test_model_whose_set_is_missing_has_no_parameters(case, client):
    omega = client.get("/api/parameters/model/OMEGA_REF").json()

    assert omega["pars"] == [] and omega["refs"] == []


def test_unknown_model_is_404(case, client):
    assert client.get("/api/parameters/model/NOPE").status_code == 404
    assert client.put("/api/parameters/model/NOPE", json={"values": {}}).status_code == 404


def test_edit_is_written_and_logged(case, client):
    response = client.put("/api/parameters/model/GEN1", json={"values": {"generator_SNom": "2500"}})

    assert response.json() == {"changed": 1, "propagated": [], "skipped": []}
    assert _value(client, "GEN1", "generator_SNom") == "2500"
    assert _value(client, "GEN1_BIS", "generator_SNom") == "2500"  # same <set>
    log = client.get("/api/parameters/changelog").json()
    assert [(e["dyn_id"], e["changes"]) for e in log] == [
        ("GEN1", [{"name": "generator_SNom", "old_value": "2000", "new_value": "2500"}]),
    ]
    assert client.get("/api/parameters/modified-files").json() == [PAR]


def test_edit_to_the_same_value_is_not_logged(case, client):
    response = client.put("/api/parameters/model/GEN1", json={"values": {"generator_SNom": "2000"}})

    assert response.json() == {"changed": 0, "propagated": [], "skipped": []}
    assert client.get("/api/parameters/changelog").json() == []


def test_value_of_the_wrong_type_is_refused_with_the_valid_ones(case, client):
    response = client.put("/api/parameters/model/GEN1",
                          json={"values": {"generator_ExcitationPu": "2.5", "generator_SNom": "2500"}})

    assert response.status_code == 422
    assert "generator_ExcitationPu" in response.json()["detail"]
    assert _value(client, "GEN1", "generator_SNom") == "2000"
    assert _value(client, "GEN1", "generator_ExcitationPu") == "1"
    assert client.get("/api/parameters/changelog").json() == []


def test_models_of_the_same_lib_are_listed(case, client):
    assert client.get("/api/parameters/model/GEN1").json()["same_lib"] == ["GEN1_BIS", "GEN2"]
    assert client.get("/api/parameters/model/LOAD1").json()["same_lib"] == []


def test_edit_is_not_propagated_unless_asked(case, client):
    client.put("/api/parameters/model/GEN1", json={"values": {"generator_SNom": "2500"}})

    assert _value(client, "GEN2", "generator_SNom") == "1150"


def test_propagated_edit_reaches_every_model_of_the_lib(case, client):
    response = client.put("/api/parameters/model/GEN1",
                          json={"values": {"generator_SNom": "2500", "generator_ExcitationPu": "1"},
                                "propagate": True})

    assert response.json() == {"changed": 1, "propagated": ["GEN2"], "skipped": []}
    assert _value(client, "GEN2", "generator_SNom") == "2500"
    # Only the changed parameter travels: GEN2 does not get the untouched one.
    assert "generator_ExcitationPu" not in {
        p["name"] for p in client.get("/api/parameters/model/GEN2").json()["pars"]}
    log = client.get("/api/parameters/changelog").json()
    assert [(e["dyn_id"], e["set_id"]) for e in log] == [("GEN1", "GEN1"), ("GEN2", "GEN2")]


def test_propagation_through_a_shared_macro_is_not_logged_twice(case, client):
    response = client.put("/api/parameters/model/GEN2",
                          json={"values": {"generator_H": "6"}, "propagate": True})

    # GEN1 gets it from the same macro, already written for GEN2.
    assert response.json() == {"changed": 1, "propagated": [], "skipped": []}
    assert _value(client, "GEN1", "generator_H") == "6"
    assert len(client.get("/api/parameters/changelog").json()) == 1


def test_propagation_leaves_a_parameter_read_from_the_network(case, upload, client):
    upload("dyd/two_loads.dyd", "par/two_loads.par")

    response = client.put("/api/parameters/model/LOAD_A",
                          json={"values": {"load_P0Pu": "0.5", "load_alpha": "1.5"}, "propagate": True})

    assert response.json() == {"changed": 2, "propagated": ["LOAD_B"],
                               "skipped": [{"dyn_id": "LOAD_B", "reason": "load_P0Pu is read from the network"}]}
    load_b = client.get("/api/parameters/model/LOAD_B").json()
    assert [r["name"] for r in load_b["refs"]] == ["load_P0Pu"]
    assert {p["name"]: p["value"] for p in load_b["pars"]}["load_alpha"] == "1.5"


def test_revert_puts_the_old_value_back(case, client):
    client.put("/api/parameters/model/GEN1", json={"values": {"generator_SNom": "2500"}})
    timestamp = client.get("/api/parameters/changelog").json()[0]["timestamp"]

    response = client.post(f"/api/parameters/changelog/GEN1/revert/{timestamp}")

    assert response.json() == {"ok": True, "warned": False}
    assert _value(client, "GEN1", "generator_SNom") == "2000"
    assert client.get("/api/parameters/changelog").json() == []


def test_revert_unknown_entry_is_404(case, client):
    assert client.post("/api/parameters/changelog/GEN1/revert/2000-01-01T00:00:00").status_code == 404


def test_restore_gives_back_the_uploaded_file(case, client, data_dir):
    client.put("/api/parameters/model/GEN2", json={"values": {"generator_H": "6"}})

    assert client.post(f"/api/parameters/restore/{PAR}").json() == {"ok": True}

    assert _value(client, "GEN2", "generator_H") == "5.4"
    assert client.get("/api/parameters/modified-files").json() == []
    assert client.get("/api/parameters/changelog").json() == []
    archive = zipfile.ZipFile(io.BytesIO(client.get("/api/files/download").content))
    assert archive.read(PAR) == (data_dir / "par" / PAR).read_bytes()  # byte for byte


def test_parameter_can_be_given_by_a_reference_and_back(case, client):
    load = client.get("/api/parameters/model/LOAD1").json()
    assert "p_pu" in load["orig_names"]                       # known from the session's .par

    response = client.put("/api/parameters/model/LOAD1/references",
                          json={"to_reference": {"load_alpha": "alpha"}, "to_value": ["load_P0Pu"]})

    assert response.status_code == 200
    load = client.get("/api/parameters/model/LOAD1").json()
    assert [(r["name"], r["origName"]) for r in load["refs"]] == [("load_alpha", "alpha")]
    assert {p["name"]: p["value"] for p in load["pars"]}["load_P0Pu"] == ""
    assert load["reference_suggestions"] == {"load_P0Pu": "p_pu"}


def test_shared_parameter_cannot_become_a_reference(case, client):
    response = client.put("/api/parameters/model/GEN2/references", json={"to_reference": {"generator_H": "h"}})

    assert response.status_code == 400
    assert client.get("/api/parameters/modified-files").json() == []


def test_network_set_of_a_job_is_editable(case, upload, client):
    upload("jobs/network_and_solver.jobs", "par/network_and_solver.par")
    models = {m["dyn_id"]: m for m in client.get("/api/parameters/models").json()}

    network = models["NETWORK [network_and_solver.jobs]"]
    assert (network["kind"], network["parFile"], network["parId"]) == ("network", "network_and_solver.par", "Network")
    assert not any(m["dyn_id"].startswith("SOLVER") for m in models.values())   # Edit Solver Params

    url = "/api/parameters/model/NETWORK [network_and_solver.jobs]"
    assert client.put(url, json={"values": {"load_Tp": "60"}}).json()["changed"] == 1
    assert _value(client, "NETWORK [network_and_solver.jobs]", "load_Tp") == "60"
