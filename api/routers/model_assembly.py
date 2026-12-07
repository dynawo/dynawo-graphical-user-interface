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

import hashlib
import os
import re
import threading

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from api.dependencies import get_session
from api.routers.dynamic_association import powsybl_interfaces
from api.session_store import UserSession
from backend.added_models import AddModelError, ModelExists, added_names, check_name, free_name, library_names, remove_model
from backend.assembly_parameters import parameters_to_give
from backend.association_generate import read_dynawo_version
from backend.connection_suggestions import Suggestion, suggest
from backend.dynawo_sources import SourcesConflict, SourcesError, apply_plan, find_sources, make_plan, sources_of
from backend.extvar_file import ExternalVariable, extvar_path, read_extvar
from backend.model_assembly import (
    Assembly,
    Connection,
    Unit,
    Issue,
    ReadAssembly,
    check,
    choices_for,
    expected_inputs,
    from_xml,
    input_state,
    open_inputs,
    propose_ids,
    read_assemblies,
    to_xml,
)
from backend.model_compiler import Compilation
from backend.model_files import (
    FileReport,
    ModelFileConflict,
    ModelFileError,
    extvar_report,
    mandatory_report,
    model_file,
    write_extvar,
    write_mandatory,
)
from backend.modelica_inspector import RESERVED_NAMES, InspectorError, ModelicaInspector, ModelInfo, resolve_folder
from backend.modelica_library import copy_library, init_candidates, is_init, list_models
from backend.modelica_toolchain import Toolchain, toolchain
from backend.powsybl_usability import propose_id, usability
from backend.saved_models import (
    SavedModelError,
    add_compiled,
    delete_model,
    is_saved,
    list_models as list_saved,
    model_folder,
    read_model,
    read_xml,
    save_model,
    sources_folder,
)
from backend.sources_check import check_in_sources
from backend.user_config import (
    add_written_file,
    forget_dynawo_sources,
    get_dynawo_sources,
    get_written_files,
    set_dynawo_sources,
)

router = APIRouter(tags=["model-assembly"])

_inspector_lock = threading.Lock()

_MAX_CONCURRENT_COMPILATIONS = int(os.environ.get("MAX_CONCURRENT_COMPILATIONS", "2"))
_compilation_slots = threading.Semaphore(_MAX_CONCURRENT_COMPILATIONS)
_compilation_lock = threading.Lock()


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


class DraftBody(UnitsBody):
    """An assembly being made. `choices`: what the user chose to connect an
    input to, by "unit.variable", null to leave it open; `manual`: the
    connections added by hand."""
    name: str
    choices: dict[str, str | None] = {}
    init_choices: dict[str, str | None] = {}
    manual: list[ConnectionBody] = []
    init_manual: list[ConnectionBody] = []
    saved: str | None = None  # saved model it comes from


class SaveBody(AssemblyBody):
    draft: DraftBody  # what the assembly was built from
    replace: bool = False  # replace the model of that name, saved or added before


class OpenXmlBody(BaseModel):
    path: str
    name: str | None = None  # of the model, when the file has several


class XmlFolderBody(BaseModel):
    path: str


class SourcesBody(AssemblyBody):
    path: str  # of the Dynawo sources
    description: str = ""
    token: str = ""  # of the plan shown
    replace: bool = False  # replace the XML of that name in the sources
    fixes: list[str] = []  # those of the plan to make
    copies: list[str] = []  # those of the plan to make
    packages: dict[str, str] = {}  # chosen for own models, by name
    remember: bool = False  # the sources were chosen by the user: remembered for the selected Dynawo


class FolderBody(BaseModel):
    folder: str = ""  # empty: the library of the selected Dynawo


class CopyBody(BaseModel):
    parent: str
    name: str


class IdsBody(BaseModel):
    models: list[str]
    taken: list[str] = []


class VariableBody(BaseModel):
    id: str
    type: str
    optional: bool = False
    default: str | None = None
    size: int | None = None


class ExtvarBody(BaseModel):
    name: str
    variables: list[VariableBody]
    token: str | None = None  # of the file the edit started from, null without a file


class MandatoryBody(BaseModel):
    name: str
    token: str | None = None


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


def _files(inspector: ModelicaInspector, name: str) -> dict[str, FileReport | None]:
    """Reports on the files of a model; an INIT model has no .extvar."""
    return {"extvar": None if is_init(name) else extvar_report(inspector, name),
            "mandatory": mandatory_report(inspector, name)}


def _file_states(inspector: ModelicaInspector, units: list[Unit]) -> list[dict]:
    """State of the files of every model of an assembly. `undeclared`: its
    inputs and terminals not in its .extvar, `unknown`: what the .extvar
    declares but the model no longer has, `parameters`: those not in its
    .mandatoryParam."""
    states = []
    for name in dict.fromkeys(n for u in units for n in (u.model, u.init) if n):
        try:
            reports = _files(inspector, name)
        except (InspectorError, ModelFileError) as exc:
            states.append({"name": name, "extvar": None, "mandatory": None, "undeclared": [], "unknown": [],
                           "parameters": [], "error": str(exc)})
            continue
        extvar, mandatory = reports["extvar"], reports["mandatory"]
        states.append({
            "name": name, "error": None, **{k: r.state if r else None for k, r in reports.items()},
            "undeclared": list(dict.fromkeys(re.split(r"[.\[]", v["id"])[0] for v in extvar.missing)) if extvar else [],
            "unknown": [v["id"] for v in extvar.unknown] if extvar else [],
            "parameters": [p["name"] for p in mandatory.missing],
        })
    return states


def _write_file(session: UserSession, name: str, write, extension: str) -> dict:
    inspector = _inspector(session)
    try:
        write(inspector)
        # Remembered, to be proposed when adding to Dynawo sources.
        path = os.path.realpath(os.path.splitext(model_file(inspector, name))[0] + extension)
        with open(path, "rb") as fh:
            add_written_file(path, hashlib.sha256(fh.read()).hexdigest())
        return files(name, session)
    except InspectorError as exc:
        raise _error(exc)
    except ModelFileConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ModelFileError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _packages(inspector: ModelicaInspector) -> frozenset[str]:
    """Top-level names of the folder."""
    return frozenset(n.partition(".")[0] for n in inspector.classes()) | RESERVED_NAMES


def _issues(inspector: ModelicaInspector, assembly: Assembly, models_: dict[str, ModelInfo],
            inits_: dict[str, ModelInfo]) -> list[Issue]:
    ddb = inspector.toolchain.library_dir
    return check(assembly, models_, inits_, library_names(ddb), added_names(ddb), _packages(inspector))


def _refuse_errors(inspector: ModelicaInspector, assembly: Assembly) -> None:
    models_, inits_, _ = _read_units(inspector, assembly.units)
    errors = [i.to_dict() for i in _issues(inspector, assembly, models_, inits_) if i.level == "error"]
    if errors:
        raise HTTPException(status_code=422, detail={"message": errors[0]["message"], "issues": errors})


@router.get("/availability")
def availability(session: UserSession = Depends(get_session)):
    """Whether the selected Dynawo can read and compile models, and why not; the sources it was built from."""
    if not session.dynawo_executable:
        reason = "No Dynawo selected: choose one in the Dynawo Version page first"
        return {"omc_version": None, "library_dir": None, "can_read": False, "can_compile": False,
                "read_problems": [reason], "compile_problems": [], "sources": None}
    return {**_toolchain(session).to_dict(), "sources": _dynawo_sources(session.dynawo_executable)}


@router.get("/draft")
def get_draft(session: UserSession = Depends(get_session)):
    """The assembly being made, null without one."""
    return session.assembly_draft


@router.put("/draft")
def put_draft(body: DraftBody, session: UserSession = Depends(get_session)):
    session.assembly_draft = body.model_dump()
    return {"ok": True}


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


@router.post("/copy-library")
def copy_of_the_library(body: CopyBody, session: UserSession = Depends(get_session)):
    """Copy the library being read to a new folder, and read the copy."""
    inspector = _inspector(session)
    try:
        copy = copy_library(inspector.folder.library_dir, body.parent, body.name)
        inspector.reload(resolve_folder(copy, inspector.toolchain.library_dir))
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
def ids(body: IdsBody, session: UserSession = Depends(get_session)):
    """An id for each model of an assembly."""
    inspector = _inspector(session)
    try:
        packages = _packages(inspector)
    except InspectorError as exc:
        raise _error(exc)
    interfaces = powsybl_interfaces(session)
    read = _read(inspector, {name: name for name in body.models}) if interfaces else {}
    preferred = {name: id_ for name, m in read.items() if (id_ := propose_id(m, interfaces))}
    return {"ids": propose_ids(body.models, set(body.taken) | packages, preferred)}


def _suggest(models_, inits_, externals) -> tuple[list[Suggestion], list[Suggestion]]:
    """Suggestions between the models, and between their INIT models."""
    expected = {unit: expected_inputs(m, externals.get(unit)) for unit, m in models_.items()}
    return suggest(models_, expected), suggest(inits_)


@router.post("/suggestions")
def suggestions(body: UnitsBody, session: UserSession = Depends(get_session)):
    """What the inputs of the units, and of their INIT models, can be connected to."""
    inspector = _inspector(session)
    units = _units(body)
    models_, inits_, externals = _read_units(inspector, units)
    connect, init_connect = _suggest(models_, inits_, externals)

    def state(s: Suggestion) -> str | None:
        return input_state(s.connector.name, externals.get(s.unit)) if s.connector.direction == "input" else None
    return {"connect": [{**s.to_dict(), "state": state(s)} for s in connect],
            "init_connect": [{**s.to_dict(), "state": None} for s in init_connect],
            "unreadable": sorted({u.id for u in units} - models_.keys())}


@router.post("/check")
def check_assembly(body: AssemblyBody, session: UserSession = Depends(get_session)):
    """Issues of an assembly, the state of its inputs, and whether PowSyBl can use it (null when not known)."""
    assembly, inspector = body.assembly(), _inspector(session)
    models_, inits_, externals = _read_units(inspector, assembly.units)
    interfaces = powsybl_interfaces(session)
    return {"issues": [i.to_dict() for i in _issues(inspector, assembly, models_, inits_)],
            "inputs": open_inputs(assembly, models_, externals),
            "usability": usability(assembly.units, models_, interfaces).to_dict() if interfaces else None}


@router.post("/files")
def file_states(body: UnitsBody, session: UserSession = Depends(get_session)):
    """State of the .extvar and .mandatoryParam of the models of an assembly."""
    inspector = _inspector(session)
    try:
        inspector.classes()
    except InspectorError as exc:
        raise _error(exc)
    return {"files": _file_states(inspector, _units(body))}


@router.get("/files")
def files(name: str, session: UserSession = Depends(get_session)):
    """The .extvar and .mandatoryParam of a model, compared with the model."""
    try:
        reports = _files(_inspector(session), name)
    except InspectorError as exc:
        raise _error(exc)
    except ModelFileError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"name": name, **{k: r.to_dict() if r else None for k, r in reports.items()}}


@router.put("/files/extvar")
def save_extvar(body: ExtvarBody, session: UserSession = Depends(get_session)):
    """Write the .extvar of a model."""
    variables = [ExternalVariable(**v.model_dump()) for v in body.variables]
    return _write_file(session, body.name, lambda i: write_extvar(i, body.name, variables, body.token),
                       ".extvar")


@router.put("/files/mandatory")
def save_mandatory(body: MandatoryBody, session: UserSession = Depends(get_session)):
    """Write the .mandatoryParam of a model."""
    return _write_file(session, body.name, lambda i: write_mandatory(i, body.name, body.token),
                       ".mandatoryParam")


@router.post("/parameters")
def parameters(body: UnitsBody, session: UserSession = Depends(get_session)):
    """Parameters a .par has to give, by unit."""
    inspector = _inspector(session)
    try:
        inspector.classes()
    except InspectorError as exc:
        raise _error(exc)
    units = []
    for unit in _units(body):
        try:
            found, error = [p.to_dict() for p in parameters_to_give(inspector, unit)], None
        except InspectorError as exc:
            found, error = [], str(exc)
        units.append({"unit": unit.id, "parameters": found, "error": error})
    return {"units": units}


@router.post("/xml")
def xml(body: AssemblyBody, session: UserSession = Depends(get_session)):
    """The XML of an assembly; refused while it has errors."""
    assembly = body.assembly()
    _refuse_errors(_inspector(session), assembly)
    return Response(to_xml(assembly), media_type="application/xml")


def _check_saved(body: SaveBody) -> None:
    """Refuse to replace another saved model without confirmation."""
    if is_saved(body.name) and body.draft.saved != body.name and not body.replace:
        raise HTTPException(status_code=409, detail={"message": f"Another model is saved as '{body.name}'",
                                                     "code": "exists"})


def _save(inspector: ModelicaInspector, assembly: Assembly, body: SaveBody) -> None:
    folder = inspector.folder
    default = folder.library_dir == inspector.toolchain.library_dir and not folder.extra
    save_model(assembly.name, to_xml(assembly), body.draft.model_dump(), folder.path, default)


@router.post("/save")
def save(body: SaveBody, session: UserSession = Depends(get_session)):
    """Save an assembly, errors included: it can be finished later."""
    assembly = body.assembly()
    try:
        folder = model_folder(assembly.name)
        _check_saved(body)
        _save(_inspector(session), assembly, body)
    except SavedModelError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"name": assembly.name, "folder": folder}


@router.post("/compile")
def start_compilation(body: SaveBody, session: UserSession = Depends(get_session)):
    """Save an assembly, compile it with the selected Dynawo and add it to its models."""
    assembly, inspector = body.assembly(), _inspector(session)
    tools = inspector.toolchain
    if not tools.can_compile:
        raise HTTPException(status_code=400, detail="; ".join(tools.read_problems + tools.compile_problems))
    try:
        inspector.reload()  # compiled as the files are now
        _refuse_errors(inspector, assembly)
        _check_saved(body)
        check_name(tools.library_dir, assembly.name, body.replace)
        extra = inspector.loaded_files()
    except InspectorError as exc:
        raise _error(exc)
    except ModelExists as exc:
        raise HTTPException(status_code=409, detail={"message": str(exc), "code": "exists"})
    except AddModelError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    with _compilation_lock:
        if session.compilation is not None and session.compilation.running:
            raise HTTPException(status_code=409, detail={"message": "A compilation is already running",
                                                         "code": "running"})
        if not _compilation_slots.acquire(blocking=False):
            raise HTTPException(status_code=503, detail="Too many compilations are running: try again shortly")
        try:
            _save(inspector, assembly, body)
        except SavedModelError as exc:
            _compilation_slots.release()
            raise HTTPException(status_code=422, detail=str(exc))

        def keep_sources(models: str | None, library: str | None) -> None:
            add_compiled(assembly.name, tools.root, os.path.join(tools.library_dir, f"{assembly.name}.so"),
                         models, library, tools.library_dir)
        session.compilation = Compilation(tools, assembly, inspector.folder, extra, body.replace,
                                          _compilation_slots.release, keep_sources)
        session.compilation.start()
    return session.compilation.to_dict()


@router.get("/compile")
def compilation_state(session: UserSession = Depends(get_session)):
    """State of the last compilation, null without one."""
    return session.compilation.to_dict() if session.compilation else None


@router.get("/compile/log")
def compilation_log(session: UserSession = Depends(get_session)):
    """Log of the last compilation; empty until it ends."""
    return Response(session.compilation.log if session.compilation else "", media_type="text/plain; charset=utf-8")


@router.post("/compile/cancel")
def cancel_compilation(session: UserSession = Depends(get_session)):
    if session.compilation is not None:
        session.compilation.cancel()
        session.compilation.join(10)
    return compilation_state(session)


# ── Saved models ─────────────────────────────────────────────────────────────

@router.get("/saved")
def saved_models(session: UserSession = Depends(get_session)):
    """Saved models, with their state for the selected Dynawo."""
    tools = _toolchain(session) if session.dynawo_executable else None
    models_ = list_saved(tools.root, tools.library_dir) if tools else list_saved(None, None)
    return {"models": [m.to_dict() for m in models_]}


def _draft_of(inspector: ModelicaInspector, assembly: Assembly, saved: dict | None = None) -> dict:
    """The draft giving the connections of an assembly, whatever is proposed now.
    `saved`: the draft it was saved with."""
    models_, inits_, externals = _read_units(inspector, assembly.units)
    if saved and any(u.id not in models_ or (u.init and u.id not in inits_) for u in assembly.units):
        return saved  # some connections cannot be told: as the user left them
    connect, init_connect = _suggest(models_, inits_, externals)
    choices, manual = choices_for(assembly.connects, connect)
    init_choices, init_manual = choices_for(assembly.init_connects, init_connect)
    as_dict = lambda connections: [{"id1": c.id1, "var1": c.var1, "id2": c.id2, "var2": c.var2} for c in connections]
    return {"name": assembly.name, "units": [{"id": u.id, "model": u.model, "init": u.init} for u in assembly.units],
            "choices": choices, "init_choices": init_choices, "manual": as_dict(manual),
            "init_manual": as_dict(init_manual), "saved": (saved or {}).get("saved")}


@router.post("/saved/{name}/open")
def open_saved(name: str, session: UserSession = Depends(get_session)):
    """Read the Modelica folder of a saved model, and give its draft."""
    content = read_model(name)
    if content is None:
        raise HTTPException(status_code=404, detail=f"'{name}' is not saved")
    inspector = _inspector(session)
    default = inspector.toolchain.library_dir
    folder, note = content.get("folder", ""), None
    if content.get("default_folder", os.path.basename(folder) == "ddb"):
        folder = default
    elif not os.path.isdir(folder):
        sources = sources_folder(name)
        note = f"The folder {folder} no longer exists"
        if sources and not os.path.isdir(os.path.join(sources, "Dynawo")):
            note += f": the models kept at the last compilation are read instead, in {sources}"
            folder = sources
        else:
            note += ": the library of the selected Dynawo is read instead" + (
                f". The files that were different are kept in {sources}" if sources else "")
            folder = default
    try:
        assembly = from_xml(read_xml(name))
        inspector.reload(resolve_folder(folder, default))
        draft = _draft_of(inspector, assembly, content["draft"])
        session.assembly_draft = DraftBody(**draft).model_dump()
        return {"draft": session.assembly_draft, "note": note, **_folder(inspector)}
    except InspectorError as exc:
        raise _error(exc)
    except (SavedModelError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=f"'{name}' cannot be opened: {exc}")


_MAX_XML_SIZE = 5 * 1024 * 1024
_MAX_XML_FILES = 2000


def _read_file(path: str) -> list[ReadAssembly]:
    """The assemblies of a file; raises OSError or ValueError."""
    with open(path, "rb") as fh:
        content = fh.read(_MAX_XML_SIZE + 1)
    if len(content) > _MAX_XML_SIZE:
        raise ValueError("it is too big")
    return read_assemblies(content)


@router.post("/xml-folder")
def xml_folder(body: XmlFolderBody, session: UserSession = Depends(get_session)):
    """The assemblies of the files of a folder; `ignored`: files without any."""
    try:
        with os.scandir(body.path) as entries:
            files = sorted((e.path for e in entries if e.name.lower().endswith((".xml", ".dyd"))
                            and not e.name.endswith(".desc.xml") and e.is_file()), key=str.lower)
    except OSError as exc:
        raise HTTPException(status_code=422, detail=f"{body.path} cannot be read: {exc.strerror}")
    if len(files) > _MAX_XML_FILES:
        raise HTTPException(status_code=422, detail=f"{body.path} has too many files: {len(files)}")
    taken = library_names(_toolchain(session).library_dir)
    models_, ignored = [], []
    for path in files:
        try:
            found = _read_file(path)
        except (OSError, ValueError):
            ignored.append(os.path.basename(path))
            continue
        models_ += [{"path": path, "name": r.assembly.name, "models": [u.model for u in r.assembly.units],
                     "connections": len(r.assembly.connects) + len(r.assembly.init_connects),
                     "in_dynawo": r.assembly.name in taken} for r in found]
    return {"folder": body.path, "models": models_, "ignored": ignored}


@router.post("/open-xml")
def open_xml(body: OpenXmlBody, session: UserSession = Depends(get_session)):
    """The draft of an assembly of a file, null when the file has several and none is named."""
    inspector = _inspector(session)
    try:
        inspector.classes()
        found = _read_file(body.path)
    except InspectorError as exc:
        raise _error(exc)
    except (OSError, ValueError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else exc
        raise HTTPException(status_code=422, detail=f"{os.path.basename(body.path)} cannot be opened: {reason}")
    names = [r.assembly.name for r in found]
    read = found[0] if len(found) == 1 else next((r for r in found if r.assembly.name == body.name), None)
    if read is None:
        return {"models": names, "draft": None, "left_out": []}
    name = free_name(inspector.toolchain.library_dir, read.assembly.name)
    session.assembly_draft = DraftBody(**{**_draft_of(inspector, read.assembly), "name": name}).model_dump()
    return {"models": names, "draft": session.assembly_draft, "left_out": read.left_out}


@router.delete("/saved/{name}")
def delete_saved(name: str, from_dynawo: bool = False, session: UserSession = Depends(get_session)):
    """Delete a saved model, and the model compiled from it in the selected Dynawo when asked."""
    running = session.compilation
    if running is not None and running.running and running.assembly.name == name:
        raise HTTPException(status_code=409, detail=f"'{name}' is being compiled")
    if not is_saved(name):
        raise HTTPException(status_code=404, detail=f"'{name}' is not saved")
    try:
        if from_dynawo:
            remove_model(_toolchain(session).library_dir, name)
        delete_model(name)
    except (AddModelError, SavedModelError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if session.assembly_draft and session.assembly_draft.get("saved") == name:
        session.assembly_draft["saved"] = None
    return saved_models(session)


# ── Dynawo sources ───────────────────────────────────────────────────────────

def _dynawo_sources(exe: str) -> dict | None:
    """Modelica folder of the sources of a Dynawo: those chosen for it, else those it was built from."""
    built = sources_of(exe)
    if (chosen := get_dynawo_sources(exe)) and chosen != built:
        try:
            return {"modelica": find_sources(chosen), "built": False}
        except SourcesError:
            pass  # moved or deleted
    return {"modelica": built, "built": True} if built else None


def _dynawo_version(exe: str) -> str | None:
    """Version of a Dynawo, e.g. 2.0.0."""
    try:
        found = re.search(r"\d+\.\d+\.\d+", read_dynawo_version(exe))
    except RuntimeError:
        return None
    return found.group() if found else None


def _plan(body: SourcesBody, session: UserSession):
    inspector, assembly = _inspector(session), body.assembly()
    try:
        models_, inits_, _ = _read_units(inspector, assembly.units)
        # Its name is judged by the sources, not by the models of the selected Dynawo.
        errors = [i for i in check(assembly, models_, inits_, packages=_packages(inspector)) if i.level == "error"]
        if errors:
            raise HTTPException(status_code=422, detail=f"The assembly has errors: {errors[0].message}")
        plan = make_plan(body.path, assembly, body.description, inspector, body.packages, get_written_files())
        if body.remember:
            set_dynawo_sources(session.dynawo_executable, plan.modelica)
        return plan
    except InspectorError as exc:
        raise _error(exc)
    except SourcesError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/sources/plan")
def sources_plan(body: SourcesBody, session: UserSession = Depends(get_session)):
    """What adding an assembly to Dynawo sources changes, and what its models need there; nothing is written."""
    return {**_plan(body, session).to_dict(), "dynawo_version": _dynawo_version(session.dynawo_executable)}


@router.post("/sources/add")
def add_to_sources(body: SourcesBody, session: UserSession = Depends(get_session)):
    """Make the changes of the plan shown."""
    plan = _plan(body, session)
    try:
        written = apply_plan(plan, body.token, body.replace, body.fixes, body.copies)
        set_dynawo_sources(session.dynawo_executable, plan.modelica)
        return {"written": written}
    except SourcesConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except SourcesError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.delete("/sources/remembered")
def forget_sources(session: UserSession = Depends(get_session)):
    """Forget the sources chosen for the selected Dynawo; those it was built from are still found."""
    if session.dynawo_executable:
        forget_dynawo_sources(session.dynawo_executable)
    return {"sources": _dynawo_sources(session.dynawo_executable) if session.dynawo_executable else None}


@router.post("/sources/check")
def check_sources(body: SourcesBody, session: UserSession = Depends(get_session)):
    """Read the assembly with the sources as they would be once added; nothing is written there."""
    plan = _plan(body, session)
    if any(c.name is None for c in plan.copies if c.id in body.copies):
        raise HTTPException(status_code=422, detail="Choose the package of each model copied")
    return {"problems": check_in_sources(plan, _inspector(session).toolchain, body.fixes, body.copies)}
