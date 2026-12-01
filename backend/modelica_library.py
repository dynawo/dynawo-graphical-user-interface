#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Models of a Modelica folder offered for an assembly, and the INIT models that suit them."""

import difflib
import os
import re
import shutil
from dataclasses import dataclass

from backend.modelica_inspector import ClassEntry, InspectorError, ModelicaInspector

# Packages of the library that hold no model to assemble.
_HIDDEN_PACKAGES = {"Examples", "UsersGuide", "AdditionalIcons", "Connectors"}

# INIT models read to rank them by what they compute.
_READ_CANDIDATES = 40


def is_init(name: str) -> bool:
    return any(part.endswith("_INIT") for part in name.split("."))


def is_usable(entry: ClassEntry) -> bool:
    parts = entry.name.split(".")
    return not entry.partial and not _HIDDEN_PACKAGES.intersection(parts[:-1])


def list_models(inspector: ModelicaInspector) -> tuple[list[ClassEntry], list[ClassEntry]]:
    """(dynamic models, INIT models) of the folder."""
    usable = [e for e in inspector.classes().values() if is_usable(e)]
    return [e for e in usable if not is_init(e.name)], [e for e in usable if is_init(e.name)]


@dataclass(frozen=True)
class InitCandidate:
    name: str
    computed: int | None  # parameters of the model it computes; None when not read
    needed: int
    inputs: int | None = None  # its inputs, to be connected; None when not read

    def to_dict(self) -> dict:
        return {"name": self.name, "computed": self.computed, "needed": self.needed, "inputs": self.inputs}


def _closeness(model: str, init: str) -> tuple:
    """Sort key: the convention, then the package, then the name."""
    package, short = model.rpartition(".")[::2]
    init_package, init_short = init.rpartition(".")[::2]
    common = 0
    for a, b in zip(package.split("."), init_package.split(".")):
        if a != b:
            break
        common += 1
    ratio = difflib.SequenceMatcher(None, short.lower(), init_short.removesuffix("_INIT").lower()).ratio()
    return init != f"{model}_INIT", init_package != package, -common, -ratio, init


def init_candidates(inspector: ModelicaInspector, name: str) -> list[InitCandidate]:
    """INIT models for a model, the most likely first."""
    model = inspector.model(name)
    needed = {p.name for p in model.parameters if not p.has_value}
    # On the network, a model starts from the load flow: an INIT model waiting for inputs suits it less.
    on_network = any(c.type == "ACPower" for c in model.connectors)
    ordered = sorted((e.name for e in list_models(inspector)[1]), key=lambda n: _closeness(name, n))
    ranked: list[tuple[tuple, InitCandidate]] = []
    for position, init in enumerate(ordered[:_READ_CANDIDATES]):
        try:
            info = inspector.model(init)
        except InspectorError:
            continue
        variables = set(info.variables)
        inputs = sum(c.direction == "input" for c in info.connectors)
        computed = len(needed & variables)
        match = (computed - (2 * inputs if on_network else 0)) / max(1, len(needed | variables))
        exact = init == f"{name}_INIT"
        ranked.append(((not exact, -match, position), InitCandidate(init, computed, len(needed), inputs)))
    ranked.sort(key=lambda r: r[0])
    return [c for _, c in ranked] + [InitCandidate(n, None, len(needed)) for n in ordered[_READ_CANDIDATES:]]


def copy_library(library_dir: str, parent: str, name: str) -> str:
    """Copy a Dynawo library to a new folder `name` of `parent`; returns that folder."""
    if not re.fullmatch(r"\w[\w.-]*", name):
        raise InspectorError(f"'{name}' is not a valid folder name: letters, digits, '_', '-' and '.' only")
    parent = os.path.abspath(parent)
    if not os.path.isdir(parent):
        raise InspectorError(f"{parent} is not a folder")
    if os.path.commonpath([os.path.realpath(parent), os.path.realpath(library_dir)]) == os.path.realpath(library_dir):
        raise InspectorError("Choose a folder out of the library to copy")
    target = os.path.join(parent, name)
    if os.path.exists(target):
        raise InspectorError(f"{target} already exists")
    temporary = f"{target}.tmp"
    try:
        os.mkdir(temporary)
        try:
            shutil.copytree(os.path.join(library_dir, "Dynawo"), os.path.join(temporary, "Dynawo"))
            os.rename(temporary, target)
        except BaseException:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
    except OSError as exc:
        raise InspectorError(f"The library cannot be copied to {target}: {exc.strerror or exc}") from exc
    return target
