#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""An OMC for the tests: answers the commands of the inspector from small
models described in Python."""

import json
import re

from backend.modelica_inspector import InspectorError, OmcMessage


def connector(name: str, kind: str = "RealInput", description: str = "", **extra) -> dict:
    """A connector component; `kind` ends with Input or Output, or is a class without direction."""
    direction = "input" if kind.endswith("Input") else "output" if kind.endswith("Output") else None
    type_: dict = {"name": f"Lib.{kind}", "restriction": "connector"}
    if direction:
        type_["prefixes"] = {"direction": direction}
    return {"$kind": "component", "name": name, "type": type_, "comment": description, **extra}


def parameter(name: str, value=None, type_: str = "Real") -> dict:
    element = {"$kind": "component", "name": name, "type": type_, "prefixes": {"variability": "parameter"}}
    if value is not None:
        element["value"] = {"binding": value}
    return element


def variable(name: str) -> dict:
    return {"$kind": "component", "name": name, "type": "Real"}


def extends(name: str, *elements: dict) -> dict:
    return {"$kind": "extends", "baseClass": {"name": name, "restriction": "model", "elements": list(elements)}}


class FakeOmc:
    """`models`: {name: (file, elements)}, the file being absolute or not; `broken`: files whose loading fails."""

    def __init__(self, models: dict[str, tuple[str, list[dict]]], broken: set[str] = frozenset(),
                 partial: set[str] = frozenset(), flat: dict[str, tuple[str, str]] | None = None) -> None:
        self.models, self.broken, self.partial = models, broken, partial
        self.flat = flat or {}  # answers of instantiateModel, by model
        self.usable, self.closed, self.sent = True, False, []

    def send(self, expression: str) -> str:
        self.sent.append(expression)
        if expression.startswith("parseFile"):
            return "{" + re.search(r"(\w+)\.mo", expression).group(1) + "}"
        if expression.startswith("loadFile"):
            file = re.search(r'"(.*)"', expression).group(1)
            if file in self.broken:
                raise InspectorError("Missing token: SEMICOLON", (OmcMessage("Missing token: SEMICOLON", file, 3, 7),))
            return "true"
        if match := re.match(r"getClassNames\((\w+),", expression):
            root = match.group(1)
            return "{" + ",".join(n for n in self.models if n.split(".")[0] == root) + "}"
        if match := re.match(r"getModelInstance\(([\w.]+),", expression):
            file, elements = self.models[match.group(1)]
            instance = {"name": match.group(1), "comment": "", "elements": elements, "source": {"filename": file}}
            return json.dumps(json.dumps(instance))
        if match := re.match(r"\{(\w+)\(", expression):
            names = re.findall(r"\(([\w.]+)\)", expression)
            answer = {"getClassRestriction": lambda n: '"model"', "getClassComment": lambda n: f'"About {n}"',
                      "getSourceFile": lambda n: f'"{self.models[n][0]}"',
                      "isPartial": lambda n: "true" if n in self.partial else "false"}[match.group(1)]
            return "{" + ",".join(answer(n) for n in names) + "}"
        return "true"

    def diagnose(self, expression: str) -> tuple[str, str]:
        """Flat model: its top-level parameters, those without a value being reported."""
        self.sent.append(expression)
        name = re.match(r"instantiateModel\(([\w.]+)\)", expression).group(1)
        if name in self.flat:
            return self.flat[name]
        parameters = [e for e in self.models[name][1] if (e.get("prefixes") or {}).get("variability") == "parameter"]
        flat = f"class {name}\n" + "".join(f"  parameter {p['type']} {p['name']} = 0;\n" for p in parameters)
        messages = "".join(f"[f.mo:1:1-1:2:writable] Error: Parameter {p['name']} has neither value nor start value, "
                           "and is fixed during initialization (fixed=true).\n" for p in parameters if "value" not in p)
        return json.dumps(flat + "end;"), messages

    def close(self) -> None:
        self.usable, self.closed = False, True


def small_library() -> dict[str, tuple[str, list[dict]]]:
    """A generator and its regulator, with their INIT models."""
    return {
        "Dynawo.Gen": ("Gen.mo", [
            extends("Dynawo.BaseGen", connector("efdPu", "VoltageModulePuInput", "Excitation voltage in pu"),
                    connector("terminal", "ACPower")),
            connector("UStatorPu", "VoltageModulePuOutput", "Stator voltage amplitude in pu (base UNom)"),
            connector("UPu", "VoltageModulePuOutput", "Voltage amplitude at terminal in pu (base UNom)"),
            connector("switchOffSignal1", "BooleanInput", "Switch-off signal 1"),
            parameter("SNom"), parameter("Efd0Pu"), parameter("H", 3.0),
        ]),
        "Dynawo.Gen_INIT": ("Gen_INIT.mo", [connector("Efd0Pu", "VoltageModulePuOutput"), parameter("SNom")]),
        "Dynawo.Reg": ("Reg.mo", [
            connector("UsPu", "RealInput", "Stator voltage in pu (base UNom)"),
            connector("UsRefPu", "RealInput", "Reference stator voltage in pu"),
            connector("efdPu", "RealOutput", "Exciter voltage"),
            connector("switchOffSignal1", "BooleanInput", "Switch-off signal 1"),
            parameter("Gain"), parameter("Efd0Pu"), parameter("Us0Pu"),
        ]),
        "Dynawo.Reg_INIT": ("Reg_INIT.mo", [connector("Efd0Pu", "RealInput"), variable("Us0Pu"), parameter("Gain")]),
        "Dynawo.Examples.Demo": ("Demo.mo", []),
        "Dynawo.BaseGen": ("BaseGen.mo", []),
    }
