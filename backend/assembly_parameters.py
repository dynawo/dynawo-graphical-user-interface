#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Parameters a .par has to give to an assembly."""

import re
from dataclasses import dataclass

from backend.model_assembly import Unit
from backend.model_files import PARAMETER_TYPES
from backend.modelica_inspector import ModelicaInspector


@dataclass(frozen=True)
class ParameterToGive:
    unit: str
    name: str  # in the .par
    type: str
    description: str
    init: bool  # of the INIT model only

    def to_dict(self) -> dict:
        return {"unit": self.unit, "name": self.name, "type": self.type, "description": self.description,
                "init": self.init}


def _head(name: str) -> str:
    return re.split(r"[.\[]", name)[0]


def par_name(unit: str, name: str) -> str:
    """Name in a .par of a Modelica variable of a unit: `a.b` is a_b, and `a[1]` is a_0_."""
    def index(match: re.Match) -> str:
        return "".join(f"_{int(i) - 1}_" for i in match[1].split(",") if i.strip().isdigit())
    flat = re.sub(r"\[([^]]*)\]", index, name).replace(".", "_")
    return f"{unit}_{flat}"


def parameters_to_give(inspector: ModelicaInspector, unit: Unit) -> list[ParameterToGive]:
    """Parameters without value of a model and of its INIT model, but those the INIT model computes."""
    dynamic = inspector.mandatory_parameters(unit.model)
    init, computed = {}, set()
    if unit.init:
        info = inspector.model(unit.init)
        init = inspector.mandatory_parameters(unit.init)
        computed = set(info.variables) | {c.name for c in info.connectors}

    def entry(model: str, name: str, type_: str, only_init: bool) -> ParameterToGive:
        description = next((p.description for p in inspector.model(model).parameters if p.name == _head(name)), "")
        return ParameterToGive(unit.id, par_name(unit.id, name), PARAMETER_TYPES[type_], description, only_init)
    given = [entry(unit.model, n, t, False) for n, t in dynamic.items()
             if n in init or (n not in computed and _head(n) not in computed)]
    return given + [entry(unit.init, n, t, True) for n, t in init.items() if n not in dynamic]
