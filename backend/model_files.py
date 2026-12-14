#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""The .extvar and .mandatoryParam next to a Modelica model: compared with the model, and written."""

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass, field

from lxml import etree

from backend.extvar_file import ExternalVariable, extvar_path, read_extvar
from backend.modelica_inspector import Connector, ModelicaInspector, ModelInfo

_DYN_NS = "http://www.rte-france.com/dynawo"

# State of a file.
OK = "ok"
MISSING = "missing"
DIFFERENT = "different"
UNREADABLE = "unreadable"
NOT_NEEDED = "not_needed"  # no file, and nothing to put in it

PARAMETER_TYPES = {"Real": "DOUBLE", "Integer": "INT", "Boolean": "BOOL", "String": "STRING"}
VARIABLE_TYPES = ("continuous", "discrete", "boolean", "continuousArray", "discreteArray")


class ModelFileError(Exception):
    """A file cannot be written."""


class ModelFileConflict(ModelFileError):
    """The file changed since it was read."""


@dataclass
class FileReport:
    path: str
    token: str | None  # of the content compared, None without a file
    state: str = OK
    missing: list[dict] = field(default_factory=list)  # in the model, not in the file
    unknown: list[dict] = field(default_factory=list)  # in the file, not in the model
    types: list[dict] = field(default_factory=list)  # in both, with different types
    content: list[dict] = field(default_factory=list)  # what the file should hold

    def to_dict(self) -> dict:
        return {"path": self.path, "token": self.token, "state": self.state, "missing": self.missing,
                "unknown": self.unknown, "types": self.types, "content": self.content}


def file_token(path: str) -> str | None:
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()[:16]
    except FileNotFoundError:
        return None


def model_file(inspector: ModelicaInspector, name: str) -> str:
    """The .mo of a model, which must hold that model only."""
    file = inspector.model(name).file or ""
    if os.path.splitext(os.path.basename(file))[0] != name.rpartition(".")[2]:
        raise ModelFileError(f"{name} is not in a file of its own")
    return file


# ── .mandatoryParam ──────────────────────────────────────────────────────────

def mandatory_path(mo_file: str) -> str:
    return os.path.splitext(mo_file)[0] + ".mandatoryParam"


def read_mandatory(path: str) -> dict[str, str] | None:
    """Types of the parameters by name, None when the file is missing or unreadable."""
    try:
        root = etree.parse(path, etree.XMLParser(resolve_entities=False, no_network=True)).getroot()
    except (OSError, etree.XMLSyntaxError):
        return None
    return {p.get("name"): p.get("type", "") for p in root.iter("mandatoryParameter") if p.get("name")}


def mandatory_report(inspector: ModelicaInspector, name: str) -> FileReport:
    path = mandatory_path(model_file(inspector, name))
    expected = {n: PARAMETER_TYPES[t] for n, t in inspector.mandatory_parameters(name).items()}
    report = FileReport(path, file_token(path), content=[{"name": n, "type": t} for n, t in expected.items()])
    if report.token is None:
        report.state = MISSING if expected else NOT_NEEDED
        report.missing = list(report.content)
        return report
    current = read_mandatory(path)
    if current is None:
        report.state, report.missing = UNREADABLE, list(report.content)
        return report
    report.missing = [p for p in report.content if p["name"] not in current]
    report.unknown = [{"name": n, "type": t} for n, t in current.items() if n not in expected]
    # Dynawo only reads the names.
    report.types = [{"name": n, "file": current[n], "model": t} for n, t in expected.items()
                    if n in current and current[n] != t]
    if report.missing or report.unknown:
        report.state = DIFFERENT
    return report


def write_mandatory(inspector: ModelicaInspector, name: str, token: str | None) -> None:
    """Write the parameters of the model; `token` is the one of the report."""
    report = mandatory_report(inspector, name)
    _write(report.path, token, "mandatoryParameters", None,
           [("mandatoryParameter", {"name": p["name"], "type": p["type"]}) for p in report.content])


# ── .extvar ──────────────────────────────────────────────────────────────────

def _head(id_: str) -> str:
    return re.split(r"[.\[]", id_)[0]


def _declarations(connector: Connector) -> list[ExternalVariable]:
    """Entries declaring an input or a terminal; empty when they cannot be told."""
    if connector.type == "ACPower":
        return [ExternalVariable(f"{connector.name}.V.{part}", "continuous") for part in ("re", "im")]
    if connector.direction != "input":
        return []
    if connector.type == "Complex":
        return [] if connector.dims else [ExternalVariable(f"{connector.name}.{part}", "continuous")
                                          for part in ("re", "im")]
    kind = {"Real": "continuous", "Integer": "discrete", "Boolean": "discrete"}.get(connector.type)
    if kind is None:
        return []
    if not connector.dims:
        return [ExternalVariable(connector.name, kind)]
    if len(connector.dims) == 1 and connector.dims[0].isdigit():
        return [ExternalVariable(connector.name, f"{kind}Array", size=int(connector.dims[0]))]
    return []


def _inherited(inspector: ModelicaInspector, model: ModelInfo) -> dict[str, list[ExternalVariable]]:
    """Declarations by connector, in the .extvar of the inherited classes, the closest first."""
    found: dict[str, list[ExternalVariable]] = {}
    classes = inspector.classes()
    for base in model.bases:
        if base not in classes:
            continue
        level: dict[str, list[ExternalVariable]] = {}
        for variable in (read_extvar(extvar_path(classes[base].file)) or {}).values():
            level.setdefault(_head(variable.id), []).append(variable)
        for head, variables in level.items():
            found.setdefault(head, variables)
    return found


def _type_mismatch(connector: Connector, variable: ExternalVariable) -> bool:
    continuous = variable.type.startswith("continuous")
    return (connector.type in ("Boolean", "Integer") and continuous) or \
        (connector.type in ("Complex", "ACPower") and not continuous)


def extvar_report(inspector: ModelicaInspector, name: str) -> FileReport:
    """`content`: the file's declarations, then the missing ones, as the
    inherited classes declare them when they do ("source": file, inherited or model)."""
    model = inspector.model(name)
    path = extvar_path(model_file(inspector, name))
    report = FileReport(path, file_token(path))
    current = read_extvar(path)
    names = {c.name for c in model.connectors} | set(model.variables)
    report.content = [{**v.to_dict(), "source": "file"} for v in (current or {}).values() if _head(v.id) in names]
    report.unknown = [v.to_dict() for v in (current or {}).values() if _head(v.id) not in names]
    for variable in (current or {}).values():
        connector = model.connector(_head(variable.id))
        if connector and _type_mismatch(connector, variable):
            report.types.append({"id": variable.id, "file": variable.type, "model": connector.type})

    declared = {_head(id_) for id_ in current or {}}
    inherited = _inherited(inspector, model)
    for connector in model.connectors:
        if connector.name in declared:
            continue
        variables, source = inherited.get(connector.name), "inherited"
        if not variables:
            variables, source = _declarations(connector), "model"
        report.missing += [{**v.to_dict(), "source": source} for v in variables]
    report.content += report.missing
    if report.token is None:
        report.state = MISSING if report.missing else NOT_NEEDED
    elif current is None:
        report.state = UNREADABLE
    elif report.missing or report.unknown or report.types:
        report.state = DIFFERENT
    return report


def _check_variables(model: ModelInfo, variables: list[ExternalVariable]) -> None:
    names = {c.name for c in model.connectors} | set(model.variables)
    seen: set[str] = set()
    for v in variables:
        if not re.fullmatch(r"[A-Za-z_]\w*(\[\d+\])?(\.[A-Za-z_]\w*(\[\d+\])?)*", v.id, re.ASCII) or _head(v.id) not in names:
            raise ModelFileError(f"'{v.id}' is not a variable of {model.name}")
        if v.id in seen:
            raise ModelFileError(f"'{v.id}' is declared twice")
        seen.add(v.id)
        if v.type not in VARIABLE_TYPES:
            raise ModelFileError(f"'{v.id}': unknown type '{v.type}'")
        if v.type.endswith("Array") and not (v.size and v.size > 0):
            raise ModelFileError(f"'{v.id}': an array needs its size")
        if v.default is not None and not re.fullmatch(r"true|false|[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", v.default):
            raise ModelFileError(f"'{v.id}': '{v.default}' is not a number, true or false")


def write_extvar(inspector: ModelicaInspector, name: str, variables: list[ExternalVariable],
                 token: str | None) -> None:
    """Write the declarations chosen by the user; `token` is the one of the report."""
    _check_variables(inspector.model(name), variables)
    if not variables:
        raise ModelFileError("There is no external variable to write")
    entries = []
    for v in variables:
        attributes = {"id": v.id, "type": v.type}
        if v.size is not None:
            attributes["size"] = str(v.size)
        if v.default is not None:
            attributes["defaultValue"] = v.default
        if v.optional:
            attributes["optional"] = "true"
        entries.append(("variable", attributes))
    _write(extvar_path(model_file(inspector, name)), token, "external_variables", _DYN_NS, entries)


# ── Writing ──────────────────────────────────────────────────────────────────

def _write(path: str, token: str | None, root_tag: str, namespace: str | None,
           entries: list[tuple[str, dict[str, str]]]) -> None:
    """Replace the content of a file, keeping the comments at its top."""
    if file_token(path) != token:
        raise ModelFileConflict(f"{os.path.basename(path)} changed since it was read")
    prefix = f"{{{namespace}}}" if namespace else ""
    root = etree.Element(prefix + root_tag, nsmap={None: namespace} if namespace else None)
    for tag, attributes in entries:
        etree.SubElement(root, prefix + tag, attributes)
    comments = []
    try:
        node = etree.parse(path, etree.XMLParser(resolve_entities=False, no_network=True)).getroot().getprevious()
        while node is not None:
            if isinstance(node, etree._Comment):
                comments.insert(0, node.text)
            node = node.getprevious()
    except (OSError, etree.XMLSyntaxError):
        pass
    for text in comments:
        root.addprevious(etree.Comment(text))
    content = etree.tostring(root.getroottree(), pretty_print=True, xml_declaration=True, encoding="UTF-8")

    temporary = None
    try:
        mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o666 & ~_umask()
        handle, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".", suffix=".tmp")
        with os.fdopen(handle, "wb") as fh:
            fh.write(content)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except OSError as exc:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
        raise ModelFileError(f"{path} cannot be written: {exc.strerror or exc}") from exc


def _umask() -> int:
    umask = os.umask(0)
    os.umask(umask)
    return umask
