#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

import json
import logging
import os
import re
import tempfile
import threading
import xml.etree.ElementTree as ET
from typing import Any, Literal

import pypowsybl
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from api.concurrency import pypowsybl_slot
from api.dependencies import get_session
from api.routers.loadflow import pypowsybl_pool
from api.session_store import UserSession
from backend.association_catalogue import EQUIPMENT, get_catalogue
from backend.association_custom import (
    UNSUPPORTED_CATEGORIES,
    additional_models_file,
    candidates,
    ddb_libraries,
    fits,
    load_shared,
    numeric_version,
    probe_interfaces_in_worker,
    save_shared,
    with_custom_models,
)
from backend.association_generate import (
    ORIGIN,
    adapt_dyd,
    adapt_jobs,
    dropped_assignments,
    generate_in_worker,
    read_dynawo_version,
    session_names,
    solver_type,
)
from backend.association_import import reconstruct
from backend.association_par import (
    FILE,
    GENERIC_PAR_PATH,
    MANUAL,
    assemble_par,
    check_rule_parameters,
    file_set_ids,
    for_powsybl,
    generic_par,
    set_ids,
    spec_key,
)
from backend.association_rules import (
    attribute_values,
    connection_notes,
    describe_attributes,
    element_table,
    automation_fields,
    get_element_type,
    load_automation_systems,
    load_element_types,
    model_library,
    models_for_element_type,
    network_models_requirement,
    required_categories,
    resolve,
)
from backend.association_rule_sets import (
    delete_rule_set,
    exists,
    list_rule_sets,
    load_rule_set,
    save_rule_set,
    valid_name,
)
from backend.association_script import build_export
from backend.desc_parser import ddb_stamp, get_lib_parameters_to_set, get_lib_symbols
from backend.jobs_parser import read_network_par, read_simulation_config, read_solver_info
from backend.user_config import load_user_config

router = APIRouter(tags=["dynamic-association"])


class Condition(BaseModel):
    attribute: str
    operator: str
    value: Any = None


class Rule(BaseModel):
    element_type: str
    conditions: list[Condition] = []
    model: str
    # Parameter set source: "file" (par_file + parameter_set_id), "generic" or
    # "manual" (parameter_set_id, default: the model name).
    par_source: str = "file"
    par_file: str = ""
    parameter_set_id: str = ""
    # Automation systems: their other fields (e.g. side), default when absent.
    fields: dict[str, str] = {}


class RulesRequest(BaseModel):
    rules: list[Rule]


class GenerationOptions(BaseModel):
    # Reference .jobs for network/solver parameters, time window and outputs
    # (default: the session's only user .jobs).
    reference_jobs: str | None = None
    # Overrides of the reference job; without a file, an empty set is created.
    network_par_file: str | None = None
    network_par_id: str | None = None
    solver_lib: str | None = None
    solver_par_file: str | None = None
    solver_par_id: str | None = None
    start_time: float | None = None
    stop_time: float | None = None


class GenerateRequest(GenerationOptions):
    rules: list[Rule]


class ImportRequest(BaseModel):
    dyd_file: str


class RuleSetRequest(BaseModel):
    rules: list[Rule]
    # Network and solver parameters, time window.
    options: dict[str, Any] | None = None

# Role of each generated .par, used to keep filled sets on regeneration.
_PAR_ROLES = {"models.par": "models", "network.par": "network", "solvers.par": "solver"}
_DEFAULT_SOLVER_LIB = "dynawo_SolverIDA"

# PowSyBl error for a missing parameter value, and the maximum number of
# placeholder rounds.
_MISSING_PARAMETER = re.compile(r"Parameter (\S+) not found in set (\S+)")
_MAX_PLACEHOLDER_ROUNDS = 20


def _catalogue() -> list[dict]:
    try:
        return get_catalogue()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not read the pypowsybl model catalogue: {exc}")


def _selected_dynawo(session: UserSession) -> tuple[str, str] | None:
    """(executable, version) of the selected Dynawo, None if none usable."""
    exe = session.dynawo_executable or load_user_config().get("dynawo_executable", "")
    if not exe or not os.path.isfile(exe):
        return None
    try:
        return exe, read_dynawo_version(exe)
    except RuntimeError:
        return None


def _custom_models(session: UserSession, version: str) -> list[dict]:
    """Models added for this Dynawo version: shared ones, then live ones."""
    shared = [{**m, "shared": True} for m in load_shared() if m["dynawo_version"] == version]
    live = [{**m, "shared": False} for m in session.association_custom_models if m["dynawo_version"] == version]
    return shared + live


def _session_catalogue(session: UserSession) -> list[dict]:
    """The catalogue with the models added for the selected Dynawo."""
    selected = _selected_dynawo(session)
    if selected is None:
        return _catalogue()
    return with_custom_models(_catalogue(), _custom_models(session, numeric_version(selected[1])))


# executable -> (stamp, libraries of its ddb).
_ddb_libraries: dict[str, tuple[int, set[str]]] = {}


def _availability(session: UserSession) -> tuple[str, set[str]] | None:
    """(version of the selected Dynawo, libraries of its ddb), None without one."""
    selected = _selected_dynawo(session)
    if selected is None:
        return None
    exe, version = selected
    stamp = ddb_stamp(exe)
    if exe not in _ddb_libraries or _ddb_libraries[exe][0] != stamp:
        _ddb_libraries[exe] = (stamp, set(ddb_libraries(exe)))
    return numeric_version(version), _ddb_libraries[exe][1]


def _not_available(model: str, version: str) -> str:
    return f"model '{model}' is not available for Dynawo {version}"


def _network(session: UserSession):
    if session.network is None:
        raise HTTPException(status_code=404, detail="No network loaded")
    return session.network


def _element_type(type_id: str) -> dict:
    entry = get_element_type(type_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Unknown element type '{type_id}'")
    return entry


def _is_generated(session: UserSession, name: str) -> bool:
    return session.uploaded_files_info.get(name, {}).get("origin") == ORIGIN


def _session_file(session: UserSession, name: str, what: str) -> str:
    if not session.session_manager.has_file(name):
        raise HTTPException(status_code=400, detail=f"{what} '{name}' is not in the session")
    return session.session_manager.get_path(name)


def _read(session: UserSession, name: str) -> bytes:
    """Current content of a session file (get_raw() returns the uploaded bytes)."""
    with open(session.session_manager.get_path(name), "rb") as fh:
        return fh.read()


def _user_par_names(session: UserSession) -> list[str]:
    """User .par files of the session, generated ones excluded."""
    return sorted(n for n, m in session.uploaded_files_info.items()
                  if m.get("ftype") == "par" and not _is_generated(session, n))


def _user_par_sets(session: UserSession) -> dict[str, set[str]]:
    """Set ids of each user .par file (cached per file version)."""
    sets = {}
    for name in _user_par_names(session):
        ids = file_set_ids(session.session_manager.get_path(name))
        if ids is not None:
            sets[name] = set(ids)
    return sets


def _generic_sets() -> set[str] | None:
    ids = file_set_ids(GENERIC_PAR_PATH)
    return set(ids) if ids is not None else None


def _tables(session: UserSession) -> dict:
    """Element tables cache of the loaded network, reset when it changes."""
    cache = session.association_tables
    if cache.get("network") is not session.network:
        cache.clear()
        cache.update(network=session.network, tables={})
    return cache["tables"]


def _table(session: UserSession, entry: dict):
    tables = _tables(session)
    if entry["id"] not in tables:
        tables[entry["id"]] = element_table(_network(session), entry)
    return tables[entry["id"]]


def _previous_generated_par(session: UserSession, role: str) -> bytes | None:
    name = next((n for n, m in session.uploaded_files_info.items()
                 if _is_generated(session, n) and m.get("role") == role), None)
    return _read(session, name) if name else None


def _manual_parameters(exe: str, rules: list[dict], catalogue: list[dict]) -> dict[str, list[tuple[str, str]]]:
    """Parameters each manual set is created with: those the models of its
    rules need, from their desc."""
    category_of = {m["name"]: c["name"] for c in catalogue for m in c["models"]}
    parameters: dict[str, dict[str, str]] = {}
    for rule in rules:
        source, _, set_id = spec_key(rule)
        if source == MANUAL:
            lib = model_library(rule["model"], category_of.get(rule["model"]))
            for name, value_type in get_lib_parameters_to_set(exe, lib):
                parameters.setdefault(set_id, {}).setdefault(name, value_type)
    return {set_id: list(names.items()) for set_id, names in parameters.items()}


def _reference_jobs(session: UserSession, requested: str | None) -> str | None:
    """Reference .jobs: the requested one, else the session's only user .jobs."""
    if requested:
        if session.uploaded_files_info.get(requested, {}).get("ftype") != "jobs":
            raise HTTPException(status_code=400, detail=f"'{requested}' is not a .jobs file of the session")
        return requested
    candidates = [n for n, m in session.uploaded_files_info.items()
                  if m.get("ftype") == "jobs" and not _is_generated(session, n)]
    return candidates[0] if len(candidates) == 1 else None


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/catalogue")
def get_association_catalogue(kind: Literal["equipment", "automation_system"] | None = None):
    """Model categories and models of the running pypowsybl build."""
    categories = _catalogue()
    if kind is not None:
        categories = [c for c in categories if c["kind"] == kind]
    return {"categories": categories}


@router.get("/element-types")
def get_element_types():
    """IIDM element types a rule can target."""
    return {"element_types": [{"id": t["id"], "label": t["label"]} for t in load_element_types()]}


@router.get("/element-types/{type_id}/attributes")
def get_element_type_attributes(type_id: str, session: UserSession = Depends(get_session)):
    """Attributes a condition can test on this element type."""
    entry = _element_type(type_id)
    with pypowsybl_slot():
        df = _table(session, entry)
    return {"element_type": type_id, "count": len(df), "attributes": describe_attributes(df),
            "not_connected": connection_notes(df)}


@router.get("/element-types/{type_id}/values")
def get_attribute_values(type_id: str, attribute: str, search: str = "", limit: int = 50,
                         session: UserSession = Depends(get_session)):
    """Values of an attribute containing `search`, for proposing ids and the like."""
    entry = _element_type(type_id)
    with pypowsybl_slot():
        df = _table(session, entry)
    if attribute not in df.columns:
        raise HTTPException(status_code=404, detail=f"Unknown attribute '{attribute}'")
    values, total = attribute_values(df, attribute, search, max(1, min(limit, 500)))
    return {"values": values, "total": total}


@router.get("/models")
def get_models(element_type: str | None = None, session: UserSession = Depends(get_session)):
    """Equipment models, those fitting `element_type` first."""
    entry = _element_type(element_type) if element_type else None
    models = models_for_element_type(entry, _session_catalogue(session))
    availability = _availability(session)
    if availability is None:
        return {"dynawo_version": None, "models": models}
    version, libraries = availability
    return {"dynawo_version": version,
            "models": [{**m, "available": m.get("lib", m["name"]) in libraries} for m in models]}


@router.get("/rules")
def get_rules(session: UserSession = Depends(get_session)):
    return {"rules": session.association_rules}


@router.put("/rules")
def put_rules(req: RulesRequest, session: UserSession = Depends(get_session)):
    """Store the rules with the session."""
    session.association_rules = [r.model_dump() for r in req.rules]
    return {"rules": session.association_rules}


@router.get("/context")
def get_context(session: UserSession = Depends(get_session)):
    """Session state used by the page."""
    exe = session.dynawo_executable or load_user_config().get("dynawo_executable", "")
    user_jobs = sorted(n for n, m in session.uploaded_files_info.items()
                       if m.get("ftype") == "jobs" and not _is_generated(session, n))
    return {
        "network_file":    session.network_name if session.network is not None else None,
        "dynawo":          exe if exe and os.path.isfile(exe) else None,
        "jobs_files":      user_jobs,
        "dyd_files":       sorted(n for n, m in session.uploaded_files_info.items() if m.get("ftype") == "dyd"),
        "default_reference_jobs": _reference_jobs(session, None),
        "generated_files": sorted(n for n in session.uploaded_files_info if _is_generated(session, n)),
        "script_available": session.association_last_generation is not None,
        # Absent keys: never set.
        "options":         session.association_options,
        "last_result":     session.association_last_result,
    }


@router.put("/options")
def put_options(req: GenerationOptions, session: UserSession = Depends(get_session)):
    """Store the generation settings with the session."""
    session.association_options = req.model_dump()
    return {"options": session.association_options}


@router.get("/parameter-sources")
def get_parameter_sources(session: UserSession = Depends(get_session)):
    """User .par files with their set ids, and the generic .par if available."""
    generic = file_set_ids(GENERIC_PAR_PATH)
    files = [{"name": n, "sets": file_set_ids(session.session_manager.get_path(n)) or []}
             for n in _user_par_names(session)]
    return {"files": files, "generic": {"available": generic is not None, "sets": generic or []}}


@router.post("/resolve")
def post_resolve(req: RulesRequest, session: UserSession = Depends(get_session)):
    """Apply the rules to the loaded network without generating: per rule its
    report, per element type its elements without a model, per model its count."""
    network = _network(session)
    catalogue = _session_catalogue(session)
    par_sets, generic_sets = _user_par_sets(session), _generic_sets()
    rules = [r.model_dump() for r in req.rules]
    with pypowsybl_slot():
        resolution = resolve(network, rules, catalogue,
                             lambda rule: check_rule_parameters(rule, par_sets, generic_sets), _tables(session))
    availability = _availability(session)
    if availability is not None:
        version, libraries = availability
        model_category = {m["name"]: c["name"] for c in catalogue for m in c["models"]}
        for rule, report in zip(rules, resolution["rules"]):
            if rule["model"] and model_library(rule["model"], model_category.get(rule["model"])) not in libraries:
                report["warnings"].append(_not_available(rule["model"], version))
    # Elements per model, in place of the assignments (one per element).
    counts: dict[str, dict] = {}
    for a in resolution.pop("assignments"):
        entry = counts.setdefault(a["model"], {"model": a["model"], "category": a["category"],
                                               "automation": bool(a.get("automation")), "count": 0})
        entry["count"] += 1
    resolution["models"] = sorted(counts.values(), key=lambda m: -m["count"])
    return resolution


def _network_or_solver_par(
    session: UserSession, par_file: str | None, set_id: str, role: str, what: str, exe: str, lib: str,
) -> tuple[bytes, str, bool]:
    """(.par content, set id, left to fill) for the network or solver parameters:
    the user's set, else a set with the parameters the desc of `lib` requires,
    without value (kept from the previous generation).
    """
    if par_file:
        _session_file(session, par_file, f"{what} parameters file")
        content = _read(session, par_file)
        if set_id not in set_ids(content):
            raise HTTPException(status_code=400, detail=f"{what} parameter set '{set_id}' is not in '{par_file}'")
        spec = (FILE, par_file, set_id)
        par, ids, _ = assemble_par([spec], {par_file: content}, None)
        return par, ids[spec], False
    spec = (MANUAL, "", set_id)
    par, ids, to_fill = assemble_par([spec], {}, None, _previous_generated_par(session, role),
                                     {set_id: get_lib_parameters_to_set(exe, lib)})
    return par, ids[spec], bool(to_fill)


@router.post("/generate")
def post_generate(req: GenerateRequest, session: UserSession = Depends(get_session)):
    """Generate the association with PowSyBl and add the .jobs/.dyd/.par to the
    session, replacing previously generated files. Rules with errors are skipped.
    """
    network = _network(session)
    iidm_name = session.network_name
    _session_file(session, iidm_name, "Network file")

    # The fake Dynawo reports the version of the selected Dynawo.
    exe = session.dynawo_executable or load_user_config().get("dynawo_executable", "")
    if not exe or not os.path.isfile(exe):
        raise HTTPException(status_code=400, detail="No Dynawo selected: choose one in the Dynawo Version page first")
    try:
        dynawo_version = read_dynawo_version(exe)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=f"Could not get the version of the selected Dynawo: {exc}")

    # Settings from the reference job unless given.
    reference = _reference_jobs(session, req.reference_jobs)
    ref_network_par, ref_network_id, ref_solver, ref_config = (None, None, None, None)
    if reference:
        ref_path = session.session_manager.get_path(reference)
        ref_network_par, ref_network_id = read_network_par(ref_path)
        ref_solver = read_solver_info(ref_path)
        ref_config = read_simulation_config(ref_path)
    solver_lib = req.solver_lib or (ref_solver.lib if ref_solver else None) or _DEFAULT_SOLVER_LIB
    powsybl_solver = solver_type(solver_lib)
    if powsybl_solver is None:
        raise HTTPException(status_code=400, detail=f"Solver '{solver_lib}' is not supported by PowSyBl (IDA or SIM only)")
    start_time = req.start_time if req.start_time is not None else (ref_config.start_time if ref_config else 0.0)
    stop_time = req.stop_time if req.stop_time is not None else (ref_config.stop_time if ref_config else 30.0)
    if stop_time <= start_time:
        raise HTTPException(status_code=400, detail="stop_time must be greater than start_time")

    rules = [r.model_dump() for r in req.rules]
    par_sets, generic_sets = _user_par_sets(session), _generic_sets()
    custom = _custom_models(session, numeric_version(dynawo_version))
    catalogue = with_custom_models(_catalogue(), custom)
    additional = additional_models_file(custom)
    # User .par of the network and solver sets; None: created empty, to fill.
    network_source = req.network_par_file or ref_network_par
    solver_source = req.solver_par_file or (ref_solver.par_file if ref_solver else None)
    network_par, network_id, network_to_fill = _network_or_solver_par(
        session, network_source, req.network_par_id or ref_network_id or "Network", "network", "Network",
        exe, "DYNModelNetwork",
    )
    solver_par, solver_id, solver_to_fill = _network_or_solver_par(
        session, solver_source, req.solver_par_id or (ref_solver.par_id if ref_solver else None) or powsybl_solver,
        "solver", "Solver", exe, solver_lib,
    )

    # PowSyBl reads converted copies of the .par files (for_powsybl); the
    # session keeps the originals.
    with tempfile.TemporaryDirectory() as tmp_dir:
        def powsybl_copy(name: str, content: bytes, placeholders: dict[str, list[str]]) -> str:
            path = os.path.join(tmp_dir, name)
            with open(path, "wb") as fh:
                fh.write(for_powsybl(content, placeholders))
            return path

        with pypowsybl_slot():
            resolution = resolve(network, rules, catalogue,
                                 lambda rule: check_rule_parameters(rule, par_sets, generic_sets), _tables(session))
            if not resolution["assignments"]:
                raise HTTPException(status_code=400, detail="The rules put a model on no element: nothing to generate")
            specs = [spec_key(rules[a["rule"]]) for a in resolution["assignments"]]
            # Only the files the rules use are read.
            par_files = {f: _read(session, f) for source, f, _ in set(specs) if source == FILE}
            models_par, set_of, models_to_fill = assemble_par(
                specs, par_files, generic_par(), _previous_generated_par(session, "models"),
                _manual_parameters(exe, [rules[a["rule"]] for a in resolution["assignments"]], catalogue),
            )
            assignments = [{**a, "parameter_set_id": set_of[spec_key(rules[a["rule"]])]}
                           for a in resolution["assignments"]]

            # PowSyBl reads some values (e.g. generator_H): sets left to fill get a
            # placeholder per missing value and must be regenerated once filled.
            fillable = {
                "models.par":  set(models_to_fill),
                "network.par": {network_id} if network_to_fill else set(),
                "solvers.par": {solver_id} if solver_to_fill else set(),
            }
            placeholders: dict[str, dict[str, list[str]]] = {name: {} for name in fillable}
            extra = {}
            if additional:
                extra["additionalModelsFile"] = os.path.join(tmp_dir, "additional_models.json")
                with open(extra["additionalModelsFile"], "w", encoding="utf-8") as fh:
                    json.dump(additional, fh)
            for _ in range(_MAX_PLACEHOLDER_ROUNDS):
                result = pypowsybl_pool().submit(
                    generate_in_worker,
                    session.session_manager.get_path(iidm_name), assignments,
                    {
                        "parametersFile":         powsybl_copy("models.par", models_par, placeholders["models.par"]),
                        "network.parametersFile": powsybl_copy("network.par", network_par, placeholders["network.par"]),
                        "network.parametersId":   network_id,
                        "solver.type":            powsybl_solver,
                        "solver.parametersFile":  powsybl_copy("solvers.par", solver_par, placeholders["solvers.par"]),
                        "solver.parametersId":    solver_id,
                        **extra,
                    },
                    start_time, stop_time, dynawo_version,
                ).result()
                missing = _MISSING_PARAMETER.search(result["error"] or "")
                if not missing:
                    break
                parameter, set_id = missing.groups()
                par_name = next((n for n, ids in fillable.items() if set_id in ids), None)
                if par_name is None or parameter in placeholders[par_name].get(set_id, []):
                    break  # missing from a user set: reported below
                placeholders[par_name].setdefault(set_id, []).append(parameter)
    if result["error"]:
        detail = f"PowSyBl could not generate the association: {result['error']}"
        if "forbid default models" in result["error"]:
            detail += f" ({network_models_requirement()})"
        raise HTTPException(status_code=422, detail=detail)
    result["files"].update({"models.par": models_par, "network.par": network_par, "solvers.par": solver_par})

    # Replace the previous generation, never a file of the user's.
    for name in [n for n in session.uploaded_files_info if _is_generated(session, n)]:
        session.session_manager.remove_file(name)
        del session.uploaded_files_info[name]
    taken = set(session.session_manager.files)
    names = session_names(sorted(result["files"]), taken)
    reference_bytes = _read(session, reference) if reference else None
    written = []
    for powsybl_name, data in sorted(result["files"].items()):
        if powsybl_name.endswith(".jobs"):
            data = adapt_jobs(data, names, iidm_name, reference_bytes)
        elif powsybl_name.endswith(".dyd"):
            data = adapt_dyd(data, names)
        name = names[powsybl_name]
        info = session.session_manager.add_file(name, data)
        session.uploaded_files_info[name] = {"size": info.size, "ftype": info.ftype, "origin": ORIGIN}
        if powsybl_name in _PAR_ROLES:
            session.uploaded_files_info[name]["role"] = _PAR_ROLES[powsybl_name]
        written.append(name)

    to_fill = [{"file": names.get("models.par"), "set": s, "for": "models",
                "needed_by_powsybl": placeholders["models.par"].get(s, [])} for s in models_to_fill]
    if network_to_fill:
        to_fill.append({"file": names.get("network.par"), "set": network_id, "for": "network",
                        "needed_by_powsybl": placeholders["network.par"].get(network_id, [])})
    if solver_to_fill:
        to_fill.append({"file": names.get("solvers.par"), "set": solver_id, "for": "solver",
                        "needed_by_powsybl": placeholders["solvers.par"].get(solver_id, [])})
    dropped = dropped_assignments(assignments, result["files"]["powsybl_dynawo.dyd"], result["report"])
    catalogue_models = {m["name"]: c["name"] for c in catalogue for m in c["models"]}
    session.association_last_generation = {
        "rules": rules,
        # Set id of each rule in the generated models .par (None if skipped).
        "set_ids": [None if report["errors"] else set_of.get(spec_key(rule), spec_key(rule)[2] or None)
                    for rule, report in zip(rules, resolution["rules"])],
        "model_category": {r["model"]: catalogue_models[r["model"]] for r in rules if r["model"] in catalogue_models},
        "iidm": iidm_name,
        "models_par": names["models.par"],
        "network_par": names["network.par"], "network_id": network_id, "network_source": network_source,
        "solver_type": powsybl_solver, "solver_par": names["solvers.par"], "solver_id": solver_id,
        "solver_source": solver_source,
        "start": start_time, "stop": stop_time,
        "dynawo_version": dynawo_version,
        "additional_models": additional,
    }
    session.association_last_result = {
        "files":          written,
        "jobs":           names.get("powsybl_dynawo.jobs"),
        "reference_jobs": reference,
        "dynawo_version": dynawo_version,
        "rules":          resolution["rules"],
        "assigned":       sum(not a.get("automation") for a in assignments) - sum(not d.get("automation") for d in dropped),
        "automation_systems": sum(bool(a.get("automation")) for a in assignments) - sum(bool(d.get("automation")) for d in dropped),
        "dropped":        dropped,
        "to_fill":        to_fill,
        "report":         result["report"],
    }
    return session.association_last_result


@router.get("/script")
def get_script(session: UserSession = Depends(get_session)):
    """Last generation as a zipped folder: a standalone pypowsybl script with
    the network, the user's .par files the rules use (and the sets filled in
    the GUI), the models added in the GUI and a README. The script runs the
    selected Dynawo by default, upgrading the job to its version."""
    generation = session.association_last_generation
    if generation is None:
        raise HTTPException(status_code=404, detail="Nothing generated yet: generate the association first")
    network = _network(session)

    def read(name: str) -> bytes:
        if not session.session_manager.has_file(name):
            raise HTTPException(status_code=409, detail=f"'{name}' is no longer in the session: generate again")
        return _read(session, name)

    selected = _selected_dynawo(session)
    with pypowsybl_slot():
        content = build_export(generation, network, read, selected[0] if selected else None, pypowsybl.__version__)
    return Response(
        content=content, media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="dynamic_association.zip"'},
    )


@router.post("/import")
def post_import(req: ImportRequest, session: UserSession = Depends(get_session)):
    """Rules giving the models of a .dyd of the session on the loaded network,
    with a report of what they cannot give. The rules are not stored."""
    network = _network(session)
    if session.uploaded_files_info.get(req.dyd_file, {}).get("ftype") != "dyd":
        raise HTTPException(status_code=400, detail=f"'{req.dyd_file}' is not a .dyd file of the session")
    catalogue = _session_catalogue(session)
    try:
        with pypowsybl_slot():
            return reconstruct(network, session.session_manager.get_path(req.dyd_file), req.dyd_file, catalogue,
                               _user_par_names(session), _tables(session))
    except ET.ParseError as exc:
        raise HTTPException(status_code=422, detail=f"Could not read '{req.dyd_file}': {exc}")


# ── Models added by the user ──────────────────────────────────────────────────

class CustomModelRequest(BaseModel):
    lib: str
    category: str
    shared: bool = False


# (executable, version) -> category interfaces; executable -> (stamp, ddb symbols).
_interfaces: dict[tuple[str, str], dict] = {}
_interfaces_lock = threading.Lock()
_ddb_symbols: dict[str, tuple[int, dict[str, tuple[list[str], list[str]]]]] = {}


def _required_dynawo(session: UserSession) -> tuple[str, str]:
    selected = _selected_dynawo(session)
    if selected is None:
        raise HTTPException(status_code=400, detail="No Dynawo selected: choose one in the Dynawo Version page first")
    return selected


def _symbols(exe: str) -> dict[str, tuple[list[str], list[str]]]:
    stamp = ddb_stamp(exe)
    if exe not in _ddb_symbols or _ddb_symbols[exe][0] != stamp:
        _ddb_symbols[exe] = (stamp, {lib: get_lib_symbols(exe, lib) for lib in ddb_libraries(exe)})
    return _ddb_symbols[exe][1]


def _category_interfaces(exe: str, version: str) -> dict:
    """What PowSyBl uses of a model of each supported category, probed once per
    Dynawo with a built-in model of the category present in its ddb; a
    category whose built-in model does not pass its own check is left out."""
    if (exe, version) in _interfaces:
        return _interfaces[(exe, version)]
    symbols = _symbols(exe)
    catalogue = {c["name"]: c for c in _catalogue()}
    in_ddb = lambda category: next((m["name"] for m in catalogue[category]["models"]
                                    if model_library(m["name"], category) in symbols), None)
    types = {c: t for t in load_element_types() for c in t["categories"]}
    probes = []
    for category in catalogue.values():
        if category["kind"] != EQUIPMENT or category["name"] in UNSUPPORTED_CATEGORIES or category["name"] not in types:
            continue
        model = in_ddb(category["name"])
        if model:
            probes.append({"category": category["name"], "element_type": types[category["name"]], "model": model})
    # Automation systems: on an element of their first type, with the equipment
    # model they need for their default field values.
    for automation in load_automation_systems():
        category = automation["category"]
        model = in_ddb(category) if category in catalogue else None
        if not model:
            continue
        fields, _ = automation_fields(automation, None)
        needed = required_categories(automation, fields)
        equipment = next(({"category": c, "model": in_ddb(c)} for c in needed or [] if c in catalogue and in_ddb(c)), None)
        if needed and equipment is None:
            continue
        probes.append({"category": category, "element_type": get_element_type(automation["element_types"][0]),
                       "model": model, "automation": {"element_fields": automation["element_fields"],
                                                      "fields": fields, "equipment": equipment}})
    with pypowsybl_slot():
        interfaces = pypowsybl_pool().submit(probe_interfaces_in_worker, version, probes).result()
    for probe in probes:
        interface = interfaces.get(probe["category"], {})
        lib = model_library(probe["model"], probe["category"])
        if "error" not in interface and (not interface.get("internal") or not fits(symbols[lib], interface)):
            interfaces[probe["category"]] = {"error": "requirements of this category could not be determined"}
        interface["automation"] = "automation" in probe
    _interfaces[(exe, version)] = interfaces
    return interfaces


def powsybl_interfaces(session: UserSession) -> dict[str, dict]:
    """What PowSyBl uses of a model of each category; empty when it cannot be known."""
    selected = _selected_dynawo(session)
    if selected is None:
        return {}
    try:
        with _interfaces_lock:
            return _category_interfaces(*selected)
    except Exception as exc:
        logging.getLogger(__name__).warning("PowSyBl categories not determined: %s", exc)
        return {}


def _custom_candidates(session: UserSession, category: str) -> tuple[str, list[str]]:
    """(Dynawo version, libraries of its ddb that can be added to `category`)."""
    if category in UNSUPPORTED_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Models cannot be added to the category '{category}'")
    exe, version = _required_dynawo(session)
    interfaces = _category_interfaces(exe, version)
    if category not in interfaces or "error" in interfaces[category]:
        raise HTTPException(status_code=400, detail=f"Models cannot be added to the category '{category}'")
    known = {model_library(m["name"], c["name"]) for c in _session_catalogue(session) for m in c["models"]}
    libraries = {lib: s for lib, s in _symbols(exe).items() if lib not in known}
    # Equipment and automation-system interfaces are compared among themselves.
    automation = interfaces[category].get("automation", False)
    same_kind = {c: i for c, i in interfaces.items() if i.get("automation", False) == automation}
    return numeric_version(version), sorted(candidates(category, same_kind, libraries))


@router.get("/custom-models")
def get_custom_models(session: UserSession = Depends(get_session)):
    """Models added for the selected Dynawo version, shared and live."""
    selected = _selected_dynawo(session)
    if selected is None:
        return {"dynawo_version": None, "models": []}
    version = numeric_version(selected[1])
    return {"dynawo_version": version, "models": _custom_models(session, version)}


@router.get("/custom-models/candidates")
def get_custom_model_candidates(category: str, session: UserSession = Depends(get_session)):
    """Libraries of the selected Dynawo that PowSyBl does not know and that fit `category`."""
    version, libs = _custom_candidates(session, category)
    return {"dynawo_version": version, "category": category, "candidates": libs}


@router.post("/custom-models")
def post_custom_model(req: CustomModelRequest, session: UserSession = Depends(get_session)):
    """Add a model for the selected Dynawo version, shared or for this session only."""
    version, libs = _custom_candidates(session, req.category)
    if req.lib not in libs:
        raise HTTPException(status_code=400, detail=f"'{req.lib}' cannot be added to the category '{req.category}'")
    exe, full_version = _required_dynawo(session)
    model = {
        "lib": req.lib, "category": req.category,
        "internal": _category_interfaces(exe, full_version)[req.category]["internal"],
        "dynawo_version": version,
        "doc": f"Added from the ddb of Dynawo {version}.",
    }
    if req.shared:
        save_shared(load_shared() + [model])
    else:
        session.association_custom_models.append(model)
    return {"dynawo_version": version, "models": _custom_models(session, version)}


@router.delete("/custom-models/{lib}")
def delete_custom_model(lib: str, shared: bool, session: UserSession = Depends(get_session)):
    """Remove an added model of the selected Dynawo version."""
    exe, full_version = _required_dynawo(session)
    version = numeric_version(full_version)
    keep = lambda m: not (m["lib"] == lib and m["dynawo_version"] == version)
    if shared:
        save_shared([m for m in load_shared() if keep(m)])
    else:
        session.association_custom_models = [m for m in session.association_custom_models if keep(m)]
    return {"dynawo_version": version, "models": _custom_models(session, version)}


# ── Saved rule sets ───────────────────────────────────────────────────────────

def _rule_set_name(name: str) -> str:
    if not valid_name(name):
        raise HTTPException(status_code=400, detail="Name: letters, digits, spaces, '.', '-' or '_' (80 at most)")
    return name


@router.get("/rule-sets")
def get_rule_sets():
    """Rule sets saved in the app's config directory."""
    return {"rule_sets": list_rule_sets()}


@router.get("/rule-sets/{name}")
def get_rule_set(name: str):
    saved = load_rule_set(_rule_set_name(name))
    if saved is None:
        raise HTTPException(status_code=404, detail=f"No saved rules named '{name}'")
    return {"name": name, **saved}


@router.put("/rule-sets/{name}")
def put_rule_set(name: str, req: RuleSetRequest, overwrite: bool = False):
    """Save rules (and generation settings) under a name; an existing set is
    replaced only with `overwrite`."""
    if exists(_rule_set_name(name)) and not overwrite:
        raise HTTPException(status_code=409, detail=f"Rules named '{name}' are already saved")
    save_rule_set(name, [r.model_dump() for r in req.rules], req.options)
    return {"rule_sets": list_rule_sets()}


@router.delete("/rule-sets/{name}")
def delete_rule_set_endpoint(name: str):
    if not delete_rule_set(_rule_set_name(name)):
        raise HTTPException(status_code=404, detail=f"No saved rules named '{name}'")
    return {"rule_sets": list_rule_sets()}
