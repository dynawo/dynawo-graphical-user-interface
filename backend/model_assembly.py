#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""An assembly of Modelica models: its checks, what it leaves open, and its XML for generate-preassembled."""

import re
from collections import defaultdict
from dataclasses import dataclass, field

from lxml import etree

from backend.connection_suggestions import compatible
from backend.extvar_file import ExternalVariable
from backend.modelica_inspector import Connector, ModelInfo

DYN_NS = "http://www.rte-france.com/dynawo"

_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]*", re.ASCII)
_KEYWORDS = set("""algorithm and annotation block break class connect connector constant constrainedby der discrete
each else elseif elsewhen encapsulated end enumeration equation expandable extends external false final flow for
function if import impure in initial inner input loop model not operator or outer output package parameter partial
protected public pure record redeclare replaceable return stream then true type when while within""".split())

# State of an input of the assembly.
CONNECTED = "connected"
TO_CONNECT = "to_connect"  # external variable with neither default nor optional: in the assembly or in the .dyd
OPTIONAL = "optional"
DEFAULT = "default"
UNDECLARED = "undeclared"  # not in the .extvar of the model
NO_EXTVAR = "no_extvar"


@dataclass(frozen=True)
class Unit:
    id: str
    model: str
    init: str | None = None


@dataclass(frozen=True)
class Connection:
    id1: str
    var1: str
    id2: str
    var2: str

    def ends(self) -> tuple[tuple[str, str], tuple[str, str]]:
        return (self.id1, self.var1), (self.id2, self.var2)


@dataclass
class Assembly:
    name: str
    units: list[Unit] = field(default_factory=list)
    connects: list[Connection] = field(default_factory=list)
    init_connects: list[Connection] = field(default_factory=list)


@dataclass(frozen=True)
class Issue:
    level: str  # error, warning
    message: str
    kind: str | None = None  # connect or initConnect, when about a connection
    index: int | None = None

    def to_dict(self) -> dict:
        return {"level": self.level, "message": self.message, "kind": self.kind, "index": self.index}


def is_identifier(text: str) -> bool:
    return bool(_IDENTIFIER.fullmatch(text)) and text not in _KEYWORDS


def propose_ids(models: list[str], taken: set[str] = frozenset(), preferred: dict[str, str] | None = None) -> list[str]:
    """An id for each model: the preferred one, else its short name; numbered when used several times."""
    used, ids = set(taken), []
    for model in models:
        short = re.sub(r"\W", "_", model.rpartition(".")[2])
        base = candidate = short[:1].lower() + short[1:] if not short[:2].isupper() else short
        base = candidate = (preferred or {}).get(model, candidate)
        number = 1
        while candidate in used or not is_identifier(candidate):
            number += 1
            candidate = f"{base}{number}"
        used.add(candidate)
        ids.append(candidate)
    return ids


# ── Checks ───────────────────────────────────────────────────────────────────

def _check_connections(kind: str, connections: list[Connection], models: dict[str, ModelInfo],
                       units: set[str]) -> list[Issue]:
    issues: list[Issue] = []
    sources: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    seen: set[frozenset] = set()
    for index, connection in enumerate(connections):
        def add(level: str, message: str) -> None:
            issues.append(Issue(level, message, kind, index))

        found: list[Connector] = []
        for unit, variable in connection.ends():
            if unit not in units:
                add("error", f"Unknown unit '{unit}'")
            elif unit not in models:
                add("error", f"'{unit}' has no INIT model" if kind == "initConnect" else f"'{unit}' cannot be read")
            elif (connector := models[unit].connector(variable)) is None:
                add("error", f"'{variable}' is not a connector of '{unit}'")
            else:
                found.append(connector)
        if len(found) < 2:
            continue
        a, b = connection.ends()
        if a == b:
            add("error", "A variable is connected to itself")
            continue
        if frozenset((a, b)) in seen:
            add("warning", "This connection is given twice")
            continue
        seen.add(frozenset((a, b)))
        if not compatible(*found):
            add("error", f"'{a[0]}.{a[1]}' ({_type(found[0])}) and '{b[0]}.{b[1]}' ({_type(found[1])}) "
                         "have different types")
            continue
        directions = (found[0].direction, found[1].direction)
        if directions == ("output", "output"):
            add("error" if kind == "connect" else "warning", "Two outputs are connected")
        elif directions == ("output", "input"):
            sources[b].add(a)
        elif directions == ("input", "output"):
            sources[a].add(b)
    for (unit, variable), given in sources.items():
        if len(given) > 1:
            names = ", ".join(f"{u}.{v}" for u, v in sorted(given))
            issues.append(Issue("error", f"'{unit}.{variable}' is connected to several outputs: {names}", kind))
    return issues


def _type(connector: Connector) -> str:
    return connector.type + (f"[{','.join(connector.dims)}]" if connector.dims else "")


def check(assembly: Assembly, models: dict[str, ModelInfo], inits: dict[str, ModelInfo],
          existing: frozenset[str] = frozenset(), added: frozenset[str] = frozenset(),
          packages: frozenset[str] = frozenset()) -> list[Issue]:
    """Issues of an assembly. `models`, `inits`: by unit id, those that can be
    read. `existing`: names of the libraries the Dynawo already has, `added`:
    those added by the GUI. `packages`: top-level names of the Modelica folder."""
    issues: list[Issue] = []
    if not is_identifier(assembly.name):
        issues.append(Issue("error", f"'{assembly.name}' is not a valid name: letters, digits and _ only"))
    elif taken := {assembly.name, f"{assembly.name}_INIT"} & packages:
        issues.append(Issue("error", f"'{min(taken)}' is the name of a model or package of the Modelica folder"))
    elif assembly.name in added:
        issues.append(Issue("warning", f"'{assembly.name}' was already added to this Dynawo: compiling replaces it"))
    elif assembly.name in existing:
        issues.append(Issue("error", f"This Dynawo already has a model named '{assembly.name}'"))
    if not assembly.units:
        issues.append(Issue("error", "The assembly has no model"))
    seen: set[str] = set()
    for unit in assembly.units:
        if not is_identifier(unit.id):
            issues.append(Issue("error", f"'{unit.id}' is not a valid id: letters, digits and _ only"))
        if unit.id in packages:
            issues.append(Issue("error", f"The id '{unit.id}' is the name of a model or package of the Modelica folder"))
        if unit.id in seen:
            issues.append(Issue("error", f"Two models have the id '{unit.id}'"))
        seen.add(unit.id)
        if unit.id not in models:
            issues.append(Issue("error", f"'{unit.model}' cannot be read"))
        if unit.init and unit.id not in inits:
            issues.append(Issue("error", f"'{unit.init}' cannot be read"))
    issues += _check_connections("connect", assembly.connects, models, seen)
    issues += _check_connections("initConnect", assembly.init_connects, inits, seen)
    return issues


# ── What is left open ────────────────────────────────────────────────────────

def input_state(variable: str, external: dict[str, ExternalVariable] | None) -> str:
    """State of an input that is not connected, from the .extvar of its model."""
    if external is None:
        return NO_EXTVAR
    found = [v for id_, v in external.items() if re.split(r"[.\[]", id_)[0] == variable]
    if not found:
        return UNDECLARED
    if all(v.optional for v in found):
        return OPTIONAL
    return DEFAULT if all(v.optional or v.default is not None for v in found) else TO_CONNECT


def expected_inputs(model: ModelInfo, external: dict[str, ExternalVariable] | None) -> set[str]:
    """Inputs of a model that must be given a value."""
    return {c.name for c in model.connectors
            if c.direction == "input" and input_state(c.name, external) in (TO_CONNECT, NO_EXTVAR)}


def open_inputs(assembly: Assembly, models: dict[str, ModelInfo],
                externals: dict[str, dict[str, ExternalVariable] | None]) -> list[dict]:
    """Every input of the assembly with its state."""
    connected = {end for c in assembly.connects for end in c.ends()}
    return [{"unit": unit.id, "variable": c.name, "description": c.description,
             "state": CONNECTED if (unit.id, c.name) in connected else input_state(c.name, externals.get(unit.id))}
            for unit in assembly.units if unit.id in models
            for c in models[unit.id].connectors if c.direction == "input"]


# ── Reopening ────────────────────────────────────────────────────────────────

def port(unit: str, variable: str) -> str:
    return f"{unit}.{variable}"


def choices_for(connections: list[Connection], suggestions: list) -> tuple[dict[str, str | None], list[Connection]]:
    """(choices, connections added by hand) giving these connections, whatever is
    proposed. A choice is what an input is connected to, null to leave it open."""
    left = list(connections)
    choices: dict[str, str | None] = {}
    for s in suggestions:
        key = (s.unit, s.connector.name)
        candidates = {(c.unit, c.variable) for c in s.candidates}
        found = next(((c, other) for c in left for this, other in (c.ends(), c.ends()[::-1])
                      if this == key and other in candidates), None)
        chosen = None
        if found:
            left.remove(found[0])
            chosen = port(*found[1])
        proposed = port(s.proposed.unit, s.proposed.variable) if s.proposed else None
        if chosen != proposed:
            choices[port(*key)] = chosen
    return choices, left


# ── XML ──────────────────────────────────────────────────────────────────────

def to_xml(assembly: Assembly) -> bytes:
    """The assembly as generate-preassembled reads it."""
    def tag(name: str) -> str:
        return f"{{{DYN_NS}}}{name}"

    root = etree.Element(tag("dynamicModelsArchitecture"), nsmap={"dyn": DYN_NS})
    model = etree.SubElement(root, tag("modelicaModel"), id=assembly.name)
    for unit in assembly.units:
        element = etree.SubElement(model, tag("unitDynamicModel"), id=unit.id, name=unit.model)
        if unit.init:
            element.set("initName", unit.init)
    for name, connections in (("connect", assembly.connects), ("initConnect", assembly.init_connects)):
        for c in connections:
            etree.SubElement(model, tag(name), id1=c.id1, var1=c.var1, id2=c.id2, var2=c.var2)
    return etree.tostring(root, pretty_print=True, xml_declaration=True, encoding="UTF-8")


@dataclass
class ReadAssembly:
    """An assembly read from an XML, with what could not be taken from it."""
    assembly: Assembly
    left_out: list[str] = field(default_factory=list)


def _tag(element) -> str:
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


def _children(element, *names: str) -> list:
    return [c for c in element if _tag(c) in names]


def _connection(element) -> Connection:
    return Connection(*(element.get(a, "") for a in ("id1", "var1", "id2", "var2")))


def _read_model(model, connectors: dict[str, list]) -> ReadAssembly:
    units = [Unit(u.get("id", ""), u.get("name", ""), u.get("initName")) for u in _children(model, "unitDynamicModel")]
    read = ReadAssembly(Assembly(model.get("id", ""), units))
    lists = {"connect": read.assembly.connects, "initConnect": read.assembly.init_connects}
    for element in _children(model, "connect", "initConnect"):
        lists[_tag(element)].append(_connection(element))
    for macro in _children(model, "macroConnect"):
        name, ends = macro.get("connector", ""), (macro.get("id1", ""), macro.get("id2", ""))
        pairs = [(_tag(c), c.get("var1", ""), c.get("var2", "")) for c in connectors.get(name, [])]
        if not pairs or any("@" in var for _, *both in pairs for var in both):
            read.left_out.append(f"the connections of the macroConnect '{name}' between '{ends[0]}' and '{ends[1]}'")
            continue
        for kind, var1, var2 in pairs:
            lists[kind].append(Connection(ends[0], var1, ends[1], var2))
    for attribute in ("useAliasing", "generateCalculatedVariables"):
        if model.get(attribute, "true").strip() in ("false", "0"):
            read.left_out.append(f"the option {attribute}=\"false\"")
    if _children(model, "staticRef", "macroStaticRef"):
        read.left_out.append("the static references")
    for unit in _children(model, "unitDynamicModel"):
        for attribute in ("moFile", "initFile", "parFile"):
            if unit.get(attribute):
                read.left_out.append(f"the {attribute} of '{unit.get('id', '')}': {unit.get(attribute)}")
    return read


def read_assemblies(content: bytes) -> list[ReadAssembly]:
    """The assemblies of an XML; raises ValueError when there is none."""
    try:
        root = etree.fromstring(content, etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError as exc:
        raise ValueError(f"not an XML file: {exc}") from None
    connectors = {m.get("id", ""): _children(m, "connect", "initConnect")
                  for m in root.iter() if _tag(m) == "macroConnector"}
    models = [_read_model(m, connectors) for m in root.iter() if _tag(m) == "modelicaModel"]
    if not models:
        raise ValueError("no modelicaModel in it")
    return models


def from_xml(content: bytes) -> Assembly:
    """The first assembly of an XML; raises ValueError when there is none."""
    return read_assemblies(content)[0].assembly
