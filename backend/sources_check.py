#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Checks an assembly with the Dynawo sources as they would be once added:
the library of the sources is copied with the files to write, then read."""

import os
import tempfile

from backend.dynawo_sources import SourcesPlan, planned_files
from backend.model_assembly import check
from backend.model_compiler import _copy_sources
from backend.modelica_inspector import RESERVED_NAMES, InspectorError, ModelicaFolder, ModelicaInspector
from backend.modelica_toolchain import Toolchain


def _problems(exc: InspectorError, work: str, modelica: str) -> list[str]:
    """Messages of an error, with the files of the sources."""
    def place(m) -> str:
        if not m.file:
            return m.message
        file = os.path.relpath(m.file, work) if m.file.startswith(work) else m.file
        return f"{file}{f':{m.line}' if m.line else ''}: {m.message}"
    found = [place(m) for m in exc.messages] or [str(exc)]
    return [p.replace(work, modelica) for p in found]


def check_in_sources(plan: SourcesPlan, toolchain: Toolchain, fixes: list[str], copies: list[str]) -> list[str]:
    """What prevents the assembly from being built with the sources once added; empty when nothing."""
    with tempfile.TemporaryDirectory(prefix="dynawo_gui_check_") as work:
        work = os.path.realpath(work)
        _copy_sources(os.path.join(plan.modelica, "Dynawo"), os.path.join(work, "Dynawo"))
        for path, content in planned_files(plan, fixes, copies).items():
            if path.endswith((".mo", ".order", ".extvar", ".mandatoryParam")) and \
                    os.path.commonpath([path, plan.modelica]) == plan.modelica:
                target = os.path.join(work, os.path.relpath(path, plan.modelica))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as fh:
                    fh.write(content)
        inspector = ModelicaInspector(toolchain, ModelicaFolder(work, work))
        try:
            classes = inspector.classes()
            problems: list[str] = []
            models, inits = {}, {}
            for unit in plan.assembly.units:
                for name, found in ((unit.model, models), (unit.init, inits)):
                    if not name:
                        continue
                    if name not in classes:
                        problems.append(f"{name} is not in the sources")
                        continue
                    try:
                        found[unit.id] = inspector.model(name)
                        # Flattened: what the compilation needs.
                        inspector.mandatory_parameters(name)
                    except InspectorError as exc:
                        problems += [f"{name}: {p}" for p in _problems(exc, work, plan.modelica)]
            if problems:
                return list(dict.fromkeys(problems))
            packages = frozenset(n.partition(".")[0] for n in classes) | RESERVED_NAMES
            return [i.message for i in check(plan.assembly, models, inits, packages=packages) if i.level == "error"]
        except InspectorError as exc:
            return _problems(exc, work, plan.modelica)
        finally:
            inspector.close()
