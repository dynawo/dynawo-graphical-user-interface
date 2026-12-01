#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Endpoints to read Modelica models and combine them into an assembly."""

import threading

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from api.dependencies import get_session
from api.session_store import UserSession
from backend.association_custom import ddb_libraries
from backend.connection_suggestions import suggest
from backend.extvar_file import ExternalVariable, extvar_path, read_extvar
from backend.model_assembly import (
    Assembly,
    Connection,
    Unit,
    check,
    expected_inputs,
    open_inputs,
    propose_ids,
    to_xml,
)
from backend.modelica_inspector import InspectorError, ModelicaInspector, ModelInfo, resolve_folder
from backend.modelica_library import init_candidates, list_models
from backend.modelica_toolchain import Toolchain, toolchain

router = APIRouter(tags=["model-assembly"])

_inspector_lock = threading.Lock()


class UnitBody(BaseModel):
    id: str
    model: str
    init: str | None = None


class ConnectionBody(BaseModel):
    id1: str
    var1: str
    id2: str
    var2: str


class UnitsBody(BaseModel):
    units: list[UnitBody]


class AssemblyBody(UnitsBody):
    name: str
    connects: list[ConnectionBody] = []
    init_connects: list[ConnectionBody] = []

    def assembly(self) -> Assembly:
        return Assembly(self.name, _units(self),
                        [Connection(**c.model_dump()) for c in self.connects],
                        [Connection(**c.model_dump()) for c in self.init_connects])


class FolderBody(BaseModel):
    folder: str = ""  # empty: the library of the selected Dynawo


class IdsBody(BaseModel):
    models: list[str]
    taken: list[str] = []


def _units(body: UnitsBody) -> list[Unit]:
    return [Unit(u.id, u.model, u.init or None) for u in body.units]


def _toolchain(session: UserSession) -> Toolchain:
    if not session.dynawo_executable:
        raise HTTPException(status_code=400, detail="No Dynawo selected: choose one in the Dynawo Version page first")
    return toolchain(session.dynawo_executable)


def _inspector(session: UserSession) -> ModelicaInspector:
    with _inspector_lock:
        if session.modelica_inspector is None:
            tools = _toolchain(session)
            if not tools.can_read:
                raise HTTPException(status_code=400, detail="; ".join(tools.read_problems))
            session.modelica_inspector = ModelicaInspector(tools, resolve_folder(tools.library_dir, tools.library_dir))
        return session.modelica_inspector


def _error(exc: InspectorError) -> HTTPException:
    return HTTPException(status_code=422, detail={"message": str(exc), "messages": [m.to_dict() for m in exc.messages]})


def _folder(inspector: ModelicaInspector) -> dict:
    folder = inspector.folder
    return {"folder": folder.path, "library_dir": folder.library_dir,
            "default": folder.path == inspector.toolchain.library_dir,
            "problems": [m.to_dict() for m in inspector.problems()]}


def _read(inspector: ModelicaInspector, names: dict[str, str | None]) -> dict[str, ModelInfo]:
    """Models by unit id; those that cannot be read are left out."""
    models = {}
    for unit, name in names.items():
        if name:
            try:
                models[unit] = inspector.model(name)
            except InspectorError:
                pass
    return models


def _read_units(inspector: ModelicaInspector, units: list[Unit]):
    """(models, INIT models, external variables) by unit id."""
    models = _read(inspector, {u.id: u.model for u in units})
    inits = _read(inspector, {u.id: u.init for u in units})
    externals: dict[str, dict[str, ExternalVariable] | None] = {
        unit: read_extvar(extvar_path(m.file)) if m.file else None for unit, m in models.items()}
    return models, inits, externals


def _existing(session: UserSession) -> frozenset[str]:
    return frozenset(ddb_libraries(session.dynawo_executable)) if session.dynawo_executable else frozenset()


@router.get("/availability")
def availability(session: UserSession = Depends(get_session)):
    """Whether the selected Dynawo can read and compile models, and why not."""
    if not session.dynawo_executable:
        reason = "No Dynawo selected: choose one in the Dynawo Version page first"
        return {"omc_version": None, "library_dir": None, "can_read": False, "can_compile": False,
                "read_problems": [reason], "compile_problems": []}
    return _toolchain(session).to_dict()


@router.get("/models")
def models(session: UserSession = Depends(get_session)):
    """Dynamic and INIT models of the Modelica folder."""
    inspector = _inspector(session)
    try:
        dynamic, init = list_models(inspector)
        folder = _folder(inspector)
    except InspectorError as exc:
        raise _error(exc)
    entry = lambda e: {"name": e.name, "description": e.description, "file": e.file}
    return {**folder, "models": [entry(e) for e in dynamic], "inits": [entry(e) for e in init]}


@router.put("/folder")
def set_folder(body: FolderBody, session: UserSession = Depends(get_session)):
    """Read another Modelica folder."""
    inspector = _inspector(session)
    default = inspector.toolchain.library_dir
    try:
        inspector.reload(resolve_folder(body.folder or default, default))
        return _folder(inspector)
    except InspectorError as exc:
        raise _error(exc)


@router.post("/reload")
def reload(session: UserSession = Depends(get_session)):
    """Read the files of the folder again."""
    inspector = _inspector(session)
    try:
        inspector.reload()
        return _folder(inspector)
    except InspectorError as exc:
        raise _error(exc)


@router.get("/model")
def model(name: str, session: UserSession = Depends(get_session)):
    """Connectors and parameters of a model."""
    try:
        return _inspector(session).model(name).to_dict()
    except InspectorError as exc:
        raise _error(exc)


@router.get("/init-candidates")
def inits(name: str, session: UserSession = Depends(get_session)):
    """INIT models for a model, the most likely first."""
    try:
        return {"candidates": [c.to_dict() for c in init_candidates(_inspector(session), name)]}
    except InspectorError as exc:
        raise _error(exc)


@router.post("/ids")
def ids(body: IdsBody):
    """An id for each model of an assembly."""
    return {"ids": propose_ids(body.models, set(body.taken))}


@router.post("/suggestions")
def suggestions(body: UnitsBody, session: UserSession = Depends(get_session)):
    """What the inputs of the units, and of their INIT models, can be connected to."""
    inspector = _inspector(session)
    units = _units(body)
    models_, inits_, externals = _read_units(inspector, units)
    expected = {unit: expected_inputs(m, externals.get(unit)) for unit, m in models_.items()}
    return {"connect": [s.to_dict() for s in suggest(models_, expected)],
            "init_connect": [s.to_dict() for s in suggest(inits_)],
            "unreadable": sorted({u.id for u in units} - models_.keys())}


@router.post("/check")
def check_assembly(body: AssemblyBody, session: UserSession = Depends(get_session)):
    """Issues of an assembly, and the state of its inputs."""
    assembly = body.assembly()
    models_, inits_, externals = _read_units(_inspector(session), assembly.units)
    return {"issues": [i.to_dict() for i in check(assembly, models_, inits_, _existing(session))],
            "inputs": open_inputs(assembly, models_, externals)}


@router.post("/xml")
def xml(body: AssemblyBody, session: UserSession = Depends(get_session)):
    """The XML of an assembly; refused while it has errors."""
    assembly = body.assembly()
    models_, inits_, _ = _read_units(_inspector(session), assembly.units)
    errors = [i.to_dict() for i in check(assembly, models_, inits_, _existing(session)) if i.level == "error"]
    if errors:
        raise HTTPException(status_code=422, detail={"message": errors[0]["message"], "issues": errors})
    return Response(to_xml(assembly), media_type="application/xml")
