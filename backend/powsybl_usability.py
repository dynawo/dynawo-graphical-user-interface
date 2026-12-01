#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Whether PowSyBl, so Dynamic Association, can use an assembly: it connects
the models of a category by the names of their variables, which start with
the ids of the units of the assembly.

`interfaces`: {category: {variables, parameters, automation}}, see association_custom."""

from dataclasses import dataclass, field

from backend.model_assembly import Unit
from backend.modelica_inspector import ModelInfo

Names = tuple[set[str], set[str]]  # variables, parameters


@dataclass
class Usability:
    categories: list[str] = field(default_factory=list)  # of PowSyBl, that can use the assembly
    renames: dict[str, str] = field(default_factory=dict)  # ids to change, when that is enough
    closest: str | None = None  # otherwise, the category nearest to it, and what it lacks
    missing: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"categories": self.categories, "renames": self.renames, "closest": self.closest,
                "missing": self.missing}


def determined(interfaces: dict[str, dict]) -> dict[str, dict]:
    """The categories whose requirements are known."""
    return {c: i for c, i in interfaces.items() if "error" not in i and i["variables"]}


def _model_names(model: ModelInfo) -> Names:
    return {c.name for c in model.connectors} | set(model.variables), {p.name for p in model.parameters}


def _has(names: set[str], required: str) -> bool:
    """`required` is a name, or is inside one: `injector_PInjPu` is in `injector`."""
    return any(required == n or required.startswith(n + "_") for n in names)


def propose_id(model: ModelInfo, interfaces: dict[str, dict]) -> str | None:
    """The id PowSyBl expects for a model having all it uses of one unit in a
    category; None when no category does, or too little to tell."""
    variables, parameters = _model_names(model)
    short = model.name.rpartition(".")[2].lower()
    best, best_score = None, (False, 2)  # in the name of the model, variables of its own
    for interface in determined(interfaces).values():
        wanted: dict[str, list[tuple[str, set[str]]]] = {}
        for required, names in ((interface["variables"], variables), (interface["parameters"], parameters)):
            for name in required:
                unit, _, rest = name.partition("_")
                wanted.setdefault(unit, []).append((rest, names))
        for unit, entries in wanted.items():
            score = (unit.lower() in short, sum(rest in names for rest, names in entries))
            if score > best_score and all(_has(names, rest) for rest, names in entries):
                best, best_score = unit, score
    return best


def _assembly_names(models: dict[str, ModelInfo]) -> Names:
    variables, parameters = set(), set()
    for unit, model in models.items():
        v, p = _model_names(model)
        variables |= {f"{unit}_{n}" for n in v}
        parameters |= {f"{unit}_{n}" for n in p}
    return variables, parameters


def _missing(names: Names, interface: dict) -> list[str]:
    return [v for v in interface["variables"] if not _has(names[0], v)] + \
        [p for p in interface["parameters"] if p not in names[1]]


def _usable(names: Names, interfaces: dict[str, dict]) -> list[str]:
    """Categories that can use these names, without those with less requirements than another."""
    fitting = {c: i for c, i in interfaces.items() if not _missing(names, i)}
    return [c for c, i in fitting.items()
            if not any(set(i["variables"]) < set(o["variables"]) for o in fitting.values()
                       if bool(o.get("automation")) == bool(i.get("automation")))]


def usability(units: list[Unit], models: dict[str, ModelInfo], interfaces: dict[str, dict]) -> Usability:
    """`models`: by unit id."""
    interfaces = determined(interfaces)
    names = _assembly_names(models)
    result = Usability(_usable(names, interfaces))
    if result.categories or not models:
        return result

    renames, taken = {}, {u.id for u in units}
    for unit, model in models.items():
        wanted = propose_id(model, interfaces)
        if wanted and wanted != unit and wanted not in taken:
            renames[unit] = wanted
            taken.add(wanted)
    if renames and _usable(_assembly_names({renames.get(u, u): m for u, m in models.items()}), interfaces):
        result.renames = renames
        return result

    lacks = {c: _missing(names, i) for c, i in interfaces.items()}
    share = lambda c: len(lacks[c]) / (len(interfaces[c]["variables"]) + len(interfaces[c]["parameters"]))
    nearest = min(interfaces, key=share, default=None)
    if nearest is not None and share(nearest) <= 0.5:
        result.closest, result.missing = nearest, lacks[nearest]
    return result
