#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Reads Modelica models with the OpenModelica compiler (OMC) of a Dynawo, through OMPython."""

import json
import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass

from backend.modelica_toolchain import Toolchain, omc_environment

_TIMEOUT = 60.0  # seconds, for one OMC command

# Names go into OMC commands: only plain dotted identifiers are accepted.
_NAME = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", re.ASCII)

# One message of an OMPython exception.
_MESSAGE = re.compile(
    r"^\d+: \[\w+:(?P<level>\w+):\d+\] \[(?P<file>.*?):\w+:(?P<line>\d+):(?P<column>\d+):\d+:\d+\] "
    r"(?P<text>.*?)(?=^\d+: \[\w+:\w+:\d+\] |\Z)", re.MULTILINE | re.DOTALL)

# What OMC says of a parameter with no value, once told not to stop at it.
_NO_VALUE = re.compile(r"Parameter (\S+) has neither value nor start value")
_NO_VALUE_OPTION = "--allowNonStandardModelica=implicitParameterStartAttribute"

# Normal for a model alone: the equation of the variable is in another model.
_EXTERNAL_DISCRETE = "does not appear on the LHS of a when-statement"

_FLAT_PARAMETER = re.compile(
    r"^\s*(?:(?:final|protected|public) )*parameter (Real|Integer|Boolean|String|enumeration\([^)]*\)) "
    r"([^\s(;=]+)", re.MULTILINE)

_STRINGS = re.compile(r'"((?:[^"\\]|\\.)*)"', re.DOTALL)

_PRIMITIVES = {"Real", "Integer", "Boolean", "String"}
RESERVED_NAMES = {"Dynawo", "Modelica", "ModelicaServices", "Complex"}
_MODEL_RESTRICTIONS = {"model", "block", "class"}

logging.getLogger("OMPython").setLevel(logging.CRITICAL)


@dataclass(frozen=True)
class OmcMessage:
    message: str
    file: str | None = None
    line: int | None = None
    column: int | None = None

    def to_dict(self) -> dict:
        return {"message": self.message, "file": self.file, "line": self.line, "column": self.column}


class InspectorError(Exception):
    """OMC refused a command, or cannot be used."""

    def __init__(self, message: str, messages: tuple[OmcMessage, ...] = ()) -> None:
        super().__init__(message)
        self.messages = messages


@dataclass(frozen=True)
class Connector:
    name: str
    type: str  # Real, Integer, Boolean, String, Complex, or the connector class when it has no direction
    direction: str | None  # input, output or None
    connector_class: str
    quantity: str | None = None  # what a typed connector carries, e.g. VoltageModulePu
    dims: tuple[str, ...] = ()
    description: str = ""
    inherited_from: str | None = None

    def to_dict(self) -> dict:
        return {"name": self.name, "type": self.type, "direction": self.direction,
                "connector_class": self.connector_class, "quantity": self.quantity, "dims": list(self.dims),
                "description": self.description, "inherited_from": self.inherited_from}


@dataclass(frozen=True)
class Parameter:
    name: str
    type: str
    has_value: bool
    description: str = ""
    inherited_from: str | None = None

    def to_dict(self) -> dict:
        return {"name": self.name, "type": self.type, "has_value": self.has_value,
                "description": self.description, "inherited_from": self.inherited_from}


@dataclass(frozen=True)
class ModelInfo:
    name: str
    description: str
    file: str | None
    connectors: tuple[Connector, ...] = ()
    parameters: tuple[Parameter, ...] = ()
    variables: tuple[str, ...] = ()  # the other public variables
    bases: tuple[str, ...] = ()  # inherited classes, the closest first

    def connector(self, name: str) -> Connector | None:
        return next((c for c in self.connectors if c.name == name), None)

    def to_dict(self) -> dict:
        return {"name": self.name, "description": self.description, "file": self.file,
                "connectors": [c.to_dict() for c in self.connectors],
                "parameters": [p.to_dict() for p in self.parameters]}


@dataclass(frozen=True)
class ClassEntry:
    """A model or block of the loaded folder."""
    name: str
    description: str
    file: str
    partial: bool


# ── Reading getModelInstance ─────────────────────────────────────────────────

def _components(node: dict, owner: str | None = None):
    """(component, class it is inherited from) of an instance, base classes included."""
    for element in node.get("elements") or []:
        if element.get("$kind") == "extends":
            base = element.get("baseClass")
            if isinstance(base, dict):
                yield from _components(base, base.get("name"))
        elif element.get("$kind") == "component":
            yield element, owner


def _bases(node: dict) -> list[str]:
    """Classes a class inherits, the closest first."""
    found, level = [], [node]
    while level:
        level = [e["baseClass"] for n in level for e in n.get("elements") or []
                 if e.get("$kind") == "extends" and isinstance(e.get("baseClass"), dict)]
        found += [n.get("name", "") for n in level]
    return list(dict.fromkeys(found))


def _is_enumeration(node) -> bool:
    return isinstance(node, dict) and (
        node.get("restriction") == "enumeration"
        or any(_is_enumeration(e.get("baseClass")) for e in node.get("elements") or [] if e.get("$kind") == "extends"))


def _primitive(node) -> tuple[str | None, str | None]:
    """(primitive type, direction) of a type; None for what it does not have."""
    if isinstance(node, str):
        return (node if node in _PRIMITIVES else None), None
    if not isinstance(node, dict):
        return None, None
    if _is_enumeration(node):
        return "Integer", None
    direction = (node.get("prefixes") or {}).get("direction")
    for element in node.get("elements") or []:
        if element.get("$kind") == "extends":
            primitive, inherited = _primitive(element.get("baseClass"))
            direction = direction or inherited
            if primitive:
                return primitive, direction
    if direction and not any(True for _ in _components(node)):
        # `connector RealInput = input Real` is given without its elements.
        name = node.get("name", "")
        return next((p for p in ("Boolean", "Integer", "String") if p in name), "Real"), direction
    return None, direction


def _class_names(node) -> list[str]:
    """Names of a type and of its base classes."""
    if isinstance(node, str):
        return [node]
    if not isinstance(node, dict):
        return []
    names = [node.get("name", "")]
    for element in node.get("elements") or []:
        if element.get("$kind") == "extends":
            names += _class_names(element.get("baseClass"))
    return names


def _is_complex(node) -> bool:
    return {"re", "im"} == {e.get("name") for e, _ in _components(node)} if isinstance(node, dict) else False


def _dims(component: dict) -> tuple[str, ...]:
    dims = component.get("dims") or {}
    return tuple(str(d) for d in dims.get("typed") or dims.get("absyn") or [])


def _disabled(component: dict) -> bool:
    condition = component.get("condition")
    if isinstance(condition, dict):
        condition = condition.get("binding")
    return condition is False


def _has_value(component: dict) -> bool:
    if (component.get("value") or {}).get("binding") is not None:
        return True
    modifiers = component.get("modifiers")
    return isinstance(modifiers, str) or (isinstance(modifiers, dict) and "$value" in modifiers)


def _connector(component: dict, owner: str | None) -> Connector | None:
    """The connector a component is, None when it is not one."""
    type_, prefixes = component.get("type"), component.get("prefixes") or {}
    restriction = type_.get("restriction", "") if isinstance(type_, dict) else ""
    if "connector" not in restriction and not prefixes.get("direction"):
        return None
    primitive, direction = _primitive(type_)
    direction = prefixes.get("direction") or direction
    class_name = (type_.get("name") if isinstance(type_, dict) else type_).split(".")[-1]
    if primitive is None:
        primitive = "Complex" if _is_complex(type_) else class_name
    quantity = re.sub(r"(Input|Output)$", "", class_name)
    if quantity == class_name or quantity in _PRIMITIVES | {"Complex", "PerUnit"}:
        quantity = None
    return Connector(component["name"], primitive, direction, class_name, quantity, _dims(component),
                     component.get("comment", ""), owner)


def read_instance(name: str, instance: dict, file: str | None = None) -> ModelInfo:
    """ModelInfo from the JSON of getModelInstance."""
    connectors: dict[str, Connector] = {}
    parameters: dict[str, Parameter] = {}
    variables: list[str] = []
    for component, owner in _components(instance):
        prefixes = component.get("prefixes") or {}
        if prefixes.get("public") is False or prefixes.get("variability") == "constant" or _disabled(component):
            continue
        key = component["name"]
        if prefixes.get("variability") == "parameter":
            type_ = component.get("type")
            primitive = _primitive(type_)[0] or _class_names(type_)[0].split(".")[-1]
            parameters.setdefault(key, Parameter(key, primitive, _has_value(component),
                                                 component.get("comment", ""), owner))
            continue
        connector = _connector(component, owner)
        if connector:
            connectors.setdefault(key, connector)
        variables.append(key)
    file = (instance.get("source") or {}).get("filename") or file
    return ModelInfo(name, instance.get("comment", ""), file, tuple(connectors.values()),
                     tuple(parameters.values()), tuple(dict.fromkeys(variables)), tuple(_bases(instance)))


# ── Folder to read ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ModelicaFolder:
    path: str
    library_dir: str  # folder holding the Dynawo package
    extra: tuple[str, ...] = ()  # files loaded after the library

    @property
    def replaces_library(self) -> bool:
        return not self.extra


def resolve_folder(path: str, default_library_dir: str) -> ModelicaFolder:
    """A folder in (or holding) a Dynawo library uses that library; any other
    folder adds its models to the default one."""
    path = os.path.abspath(path)
    if not os.path.isdir(path):
        raise InspectorError(f"{path} is not a folder")
    if os.path.isfile(os.path.join(path, "Dynawo", "package.mo")):
        return ModelicaFolder(path, path)
    top = path
    while os.path.isfile(os.path.join(os.path.dirname(top), "package.mo")):
        top = os.path.dirname(top)
    if os.path.basename(top) == "Dynawo" and os.path.isfile(os.path.join(top, "package.mo")):
        return ModelicaFolder(path, os.path.dirname(top))
    if os.path.isfile(os.path.join(path, "package.mo")):
        return ModelicaFolder(path, default_library_dir, (os.path.join(path, "package.mo"),))
    extra = []
    for entry in sorted(os.listdir(path)):
        full = os.path.join(path, entry)
        if entry.endswith(".mo") and os.path.isfile(full):
            extra.append(full)
        elif os.path.isfile(os.path.join(full, "package.mo")):
            extra.append(os.path.join(full, "package.mo"))
    if not extra:
        raise InspectorError(f"No Modelica model in {path}")
    return ModelicaFolder(path, default_library_dir, tuple(extra))


# ── OMC session ──────────────────────────────────────────────────────────────

def _messages(error: str) -> tuple[OmcMessage, ...]:
    found = []
    for m in _MESSAGE.finditer(error):
        if m["level"] == "error":
            at = bool(m["file"])
            found.append(OmcMessage(m["text"].strip(), m["file"] or None,
                                    int(m["line"]) if at else None, int(m["column"]) if at else None))
    return tuple(found)


class OmcSession:
    """One OMC process."""

    def __init__(self, toolchain: Toolchain) -> None:
        import zmq
        from OMPython import OMCSessionLocal

        env = omc_environment(toolchain.root, toolchain.omc_home)

        class _Session(OMCSessionLocal):
            def _omc_process_get(self) -> subprocess.Popen:
                command = [os.path.join(toolchain.omc_home, "bin", "omc"), "--locale=C",
                           "--interactive=zmq", f"-z={self._random_string}"]
                return subprocess.Popen(command, stdout=self._omc_loghandle, stderr=self._omc_loghandle, env=env)

        try:
            self._session = _Session(timeout=_TIMEOUT, omhome=toolchain.omc_home)
        except Exception as exc:
            raise InspectorError(f"The OpenModelica compiler does not start: {exc}") from exc
        # OMPython waits for ever when OMC dies.
        self._session._omc_zmq.setsockopt(zmq.RCVTIMEO, int(_TIMEOUT * 1000))
        self._process = self._session._omc_process
        self.usable = True

    def send(self, expression: str) -> str:
        from OMPython import OMSessionException

        try:
            return self._session.sendExpression(expression, parsed=False).strip()
        except OMSessionException as exc:
            messages = _messages(str(exc))
            raise InspectorError(messages[0].message if messages else str(exc), messages) from exc
        except Exception as exc:
            self.usable = False
            raise InspectorError("The OpenModelica compiler does not answer") from exc

    def diagnose(self, expression: str) -> tuple[str, str]:
        """(answer, messages) of a command whose errors are expected."""
        try:
            replies = []
            for text in (expression, "getErrorString()"):
                self._session._omc_zmq.send_string(text)
                replies.append(self._session._omc_zmq.recv_string())
            return replies[0], replies[1]
        except Exception as exc:
            self.usable = False
            raise InspectorError("The OpenModelica compiler does not answer") from exc

    def close(self) -> None:
        self.usable = False
        session, self._session = self._session, None
        if session is None:
            return
        log = session._omc_logfile
        try:
            session.__del__()
        except Exception:
            session._omc_zmq = None
        if self._process.poll() is None:
            self._process.kill()
            self._process.wait()
        try:
            os.unlink(log)
        except OSError:
            pass


def _quote(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


class ModelicaInspector:
    """Models of one folder, read with the OMC of one Dynawo. OMC starts at the first reading."""

    def __init__(self, toolchain: Toolchain, folder: ModelicaFolder, session_factory=None) -> None:
        self.toolchain = toolchain
        self.folder = folder
        self.last_used = time.monotonic()
        self._factory = session_factory or OmcSession
        self._lock = threading.RLock()
        self._omc = None
        self._classes: dict[str, ClassEntry] = {}
        self._models: dict[str, ModelInfo] = {}
        self._mandatory: dict[str, dict[str, str]] = {}
        self._problems: tuple[OmcMessage, ...] = ()
        self._loaded: tuple[str, ...] = ()

    def _start(self):
        """A new OMC with the folder loaded: (OMC, classes, problems of the added files, those loaded)."""
        omc = self._factory(self.toolchain)
        try:
            omc.send(f'setCommandLineOptions("{_NO_VALUE_OPTION}")')
            omc.send(f"setModelicaPath({_quote(os.path.join(self.toolchain.omc_home, 'lib', 'omlibrary'))})")
            omc.send("loadModel(Modelica)")
            omc.send(f"loadFile({_quote(os.path.join(self.folder.library_dir, 'Dynawo', 'package.mo'))})")
            roots, problems, loaded = ["Dynawo"], [], []
            for file in self.folder.extra:
                added, issue = self._load_extra(omc, file)
                roots += added
                problems += issue
                if not issue:
                    loaded.append(file)
            return omc, self._list(omc, roots), tuple(problems), tuple(loaded)
        except BaseException:
            omc.close()
            raise

    @staticmethod
    def _load_extra(omc, file: str) -> tuple[list[str], list[OmcMessage]]:
        """(top-level classes a file adds, why it cannot be used)."""
        try:
            with open(file, encoding="utf-8", errors="replace") as fh:
                within = re.search(r"^\s*within\s+([\w.]+)\s*;", fh.read(), re.MULTILINE)
            if within:
                return [], [OmcMessage(f"Declares 'within {within.group(1)}' but is not in that package", file)]
            names = re.findall(r"[\w.]+", omc.send(f"parseFile({_quote(file)})"))
            if reserved := RESERVED_NAMES.intersection(names):
                return [], [OmcMessage(f"Redefines {', '.join(sorted(reserved))}", file)]
            omc.send(f"loadFile({_quote(file)})")
            return names, []
        except InspectorError as exc:
            return [], list(exc.messages) or [OmcMessage(str(exc), file)]
        except OSError as exc:
            return [], [OmcMessage(str(exc), file)]

    @staticmethod
    def _list(omc, roots: list[str]) -> dict[str, ClassEntry]:
        names: list[str] = []
        for root in roots:
            answer = omc.send(f"getClassNames({root}, recursive=true, qualified=true, sort=true)")
            names += [n for n in re.findall(r"[^{},\s]+", answer) if _NAME.fullmatch(n)]
        names = list(dict.fromkeys(names))
        if not names:
            return {}

        def ask(function: str) -> list[str]:
            answer = omc.send("{" + ",".join(f"{function}({n})" for n in names) + "}")
            if function == "isPartial":
                return re.findall(r"true|false", answer)
            return [_unescape(s) for s in _STRINGS.findall(answer)]

        columns = [ask(f) for f in ("getClassRestriction", "getClassComment", "getSourceFile", "isPartial")]
        if any(len(c) != len(names) for c in columns):
            raise InspectorError("Unexpected answer of the OpenModelica compiler")
        return {name: ClassEntry(name, comment, file, partial == "true")
                for name, restriction, comment, file, partial in zip(names, *columns)
                if restriction in _MODEL_RESTRICTIONS}

    def _ready(self) -> None:
        self.last_used = time.monotonic()
        if self._omc is not None and not self._omc.usable:
            self.close()
        if self._omc is None:
            self._omc, self._classes, self._problems, self._loaded = self._start()

    def classes(self) -> dict[str, ClassEntry]:
        """Models and blocks of the folder, by name."""
        with self._lock:
            self._ready()
            return dict(self._classes)

    def problems(self) -> tuple[OmcMessage, ...]:
        """Files of the folder that could not be loaded."""
        with self._lock:
            self._ready()
            return self._problems

    def loaded_files(self) -> tuple[str, ...]:
        """Files of the folder loaded after the library."""
        with self._lock:
            self._ready()
            return self._loaded

    def model(self, name: str) -> ModelInfo:
        with self._lock:
            self._ready()
            if name in self._models:
                return self._models[name]
            entry = self._classes.get(name)
            if entry is None:
                raise InspectorError(f"{name} is not a model of this folder")
            answer = self._omc.send(f'getModelInstance({name}, "", false)')
            try:
                instance = json.loads(json.loads(answer))
            except ValueError as exc:
                raise InspectorError(f"{name} cannot be read") from exc
            self._models[name] = read_instance(name, instance, entry.file)
            return self._models[name]

    def mandatory_parameters(self, name: str) -> dict[str, str]:
        """Parameters with no value of a model, nested ones included, with their type."""
        with self._lock:
            self._ready()
            if name in self._mandatory:
                return self._mandatory[name]
            if name not in self._classes:
                raise InspectorError(f"{name} is not a model of this folder")
            answer, messages = self._omc.diagnose(f"instantiateModel({name})")
            flat = _unescape(answer)
            if not flat.strip().strip('"'):
                errors = [e for e in re.findall(r"Error: (.*)", messages) if not _NO_VALUE.search(e)]
                if not errors or any(_EXTERNAL_DISCRETE not in e for e in errors):
                    raise InspectorError(errors[0].strip(' "') if errors else f"{name} cannot be instantiated")
            types: dict[str, str] = {}
            elements: dict[str, list[str]] = {}
            for type_, variable in _FLAT_PARAMETER.findall(flat):
                types[variable] = type_
                if variable.endswith("]"):
                    elements.setdefault(variable[:variable.rindex("[")], []).append(variable)
            found: dict[str, str] = {}
            for parameter in dict.fromkeys(_NO_VALUE.findall(messages)):
                for variable in elements.get(parameter, [parameter]):
                    found[variable] = "Integer" if types.get(variable, "").startswith("enum") else \
                        types.get(variable) or self._declared_type(name, variable)
            self._mandatory[name] = found
            return found

    def _declared_type(self, name: str, parameter: str) -> str:
        """Type of a top-level parameter, Real when not known."""
        type_ = next((p.type for p in self.model(name).parameters if p.name == parameter), "Real")
        return type_ if type_ in _PRIMITIVES else "Real"

    def reload(self, folder: ModelicaFolder | None = None) -> None:
        """Read the files again; what was loaded is kept when they cannot be."""
        with self._lock:
            self.last_used = time.monotonic()
            previous = self.folder
            self.folder = folder or previous
            try:
                omc, classes, problems, loaded = self._start()
            except BaseException:
                self.folder = previous
                raise
            self.close()
            self._omc, self._classes, self._problems, self._loaded = omc, classes, problems, loaded

    def idle(self, seconds: float) -> bool:
        """Whether OMC runs and has not been used for that long."""
        return self._omc is not None and time.monotonic() - self.last_used > seconds

    def close(self) -> None:
        """Stop OMC; it starts again at the next reading."""
        with self._lock:
            omc, self._omc = self._omc, None
            self._classes, self._models, self._mandatory, self._problems, self._loaded = {}, {}, {}, (), ()
            if omc is not None:
                omc.close()
