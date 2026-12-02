#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""A Dynawo whose compiler is a script: it writes the files of a compiled model."""

import os
import textwrap
from pathlib import Path

from backend.modelica_toolchain import Toolchain

# Stands for bin/launcher --generate-preassembled --model-list <xml> --output-dir <dir> [options].
_LAUNCHER = """\
    #!/bin/sh
    name=$(basename "$3" .xml)
    out=$5
    echo "$*" > "$DYNAWO_INSTALL_DIR/called"
    echo "Executing command : omcDynawo compileModelicaToC-$name.mos"
    {before}
    echo "library of $name" > "$out/$name.so"
    echo "<external_variables/>" > "$out/$name.extvar"
"""

_DUMP_MODEL = """\
    #!/bin/sh
    {before}
    echo "<model/>" > "$4"
"""


def _script(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content))
    os.chmod(path, 0o755)


def make_fake_compiler(root: Path, before: str = "", before_dump: str = "") -> Toolchain:
    """`before`, `before_dump`: shell commands run before each tool writes its files."""
    (root / "ddb" / "Dynawo").mkdir(parents=True, exist_ok=True)
    _script(root / "bin" / "launcher", _LAUNCHER.replace("{before}", before))
    _script(root / "sbin" / "dumpModel", _DUMP_MODEL.replace("{before}", before_dump))
    return Toolchain(str(root), str(root / "OpenModelica"), "1.24.5", str(root / "ddb"))
