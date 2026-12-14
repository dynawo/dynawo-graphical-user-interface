#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""A small Dynawo source tree."""

from pathlib import Path

PREASSEMBLED = """\
# Preassembled models

set(MODELICA_PREASSEMBLED_MODELS
  Bus.xml
  GenA.xml
  # a comment
  GenC.xml
  Load.xml
  )

foreach( FILE ${MODELICA_PREASSEMBLED_MODELS} )
  compile_preassembled_model(${FILE})
endforeach( FILE )
"""


def make_sources(root: Path) -> Path:
    """The tree, with the model Dynawo.Machines.Alternator; returns its folder of Modelica models."""
    modelica = root / "dynawo" / "sources" / "Models" / "Modelica"
    (modelica / "PreassembledModels").mkdir(parents=True)
    (modelica / "Dynawo" / "Machines").mkdir(parents=True)
    for file, content in {
        "PreassembledModels/CMakeLists.txt": PREASSEMBLED,
        "Dynawo/package.mo": "package Dynawo end Dynawo;",
        "Dynawo/CMakeLists.txt": "add_subdirectory(Machines M)\n",
        "Dynawo/Machines/CMakeLists.txt": "set(MODEL_FILES\n  # files of the models\n  package.mo\n  Alternator.mo\n"
                                          "  Alternator.extvar\n  )\n",
        "Dynawo/Machines/package.order": "Alternator\n",
        "Dynawo/Machines/Alternator.mo": "model Alternator end Alternator;\n",
        "Dynawo/Machines/Alternator.extvar": "<external_variables/>\n",
    }.items():
        (modelica / file).write_text(content)
    (root / "dynawo" / "CMakeLists.txt").write_text(
        "set(DYNAWO_VERSION_MAJOR 2)\nset(DYNAWO_VERSION_MINOR 0)\nset(DYNAWO_VERSION_PATCH 1)\n")
    return modelica
