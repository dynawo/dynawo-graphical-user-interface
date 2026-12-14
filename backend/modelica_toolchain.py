#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""What a Dynawo install offers to read Modelica models and compile assemblies."""

import functools
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field

# Earlier versions ship an OpenModelica without the commands the models are read with.
MIN_DYNAWO_VERSION = (2, 0, 0)
MIN_OMC_VERSION = (1, 24)

_VERSION = re.compile(r"(\d+(?:\.\d+)+)")


@dataclass(frozen=True)
class Toolchain:
    root: str
    omc_home: str
    omc_version: str | None
    library_dir: str  # folder holding the Dynawo package
    read_problems: tuple[str, ...] = field(default=())
    compile_problems: tuple[str, ...] = field(default=())

    @property
    def can_read(self) -> bool:
        return not self.read_problems

    @property
    def can_compile(self) -> bool:
        return not self.read_problems and not self.compile_problems

    def to_dict(self) -> dict:
        return {
            "omc_version": self.omc_version,
            "library_dir": self.library_dir,
            "can_read": self.can_read,
            "can_compile": self.can_compile,
            "read_problems": list(self.read_problems),
            "compile_problems": list(self.compile_problems),
        }


def omc_environment(root: str, omc_home: str) -> dict[str, str]:
    """Environment running the OMC of a Dynawo, whatever OpenModelica the machine has."""
    env = os.environ.copy()
    env["OPENMODELICAHOME"] = omc_home
    env["PATH"] = os.pathsep.join([os.path.join(omc_home, "bin"), env.get("PATH", "")])
    libs = [os.path.join(root, "lib"), env.get("LD_LIBRARY_PATH", "")]
    env["LD_LIBRARY_PATH"] = os.pathsep.join(p for p in libs if p)
    return env


@functools.lru_cache(maxsize=16)
def _omc_version(omc: str, _mtime: float, root: str, omc_home: str) -> str | None:
    try:
        out = subprocess.run([omc, "--version"], capture_output=True, text=True, timeout=20,
                             env=omc_environment(root, omc_home)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = _VERSION.search(out)
    return match.group(1) if match else None


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in _VERSION.search(version).group(1).split("."))


def _too_old(exe: str) -> str | None:
    """The version of the Dynawo when it is before 2.0.0; None when it is not, or cannot be told."""
    from backend.association_generate import read_dynawo_version

    try:
        version = read_dynawo_version(exe)
        return version if _numbers(version) < MIN_DYNAWO_VERSION else None
    except (RuntimeError, AttributeError, ValueError):
        return None


def toolchain(exe: str) -> Toolchain:
    """Toolchain of the Dynawo whose dynawo.sh is `exe`."""
    root = os.path.dirname(os.path.abspath(exe))
    omc_home = os.path.join(root, "OpenModelica")
    omc = os.path.join(omc_home, "bin", "omc")
    library_dir = os.path.join(root, "ddb")

    read: list[str] = []
    version = None
    needed = ".".join(str(n) for n in MIN_DYNAWO_VERSION)
    if old := _too_old(exe):
        read.append(f"Model Assembly needs Dynawo {needed} or later: earlier versions do not support it "
                    f"(this one is {old.split()[0]})")
    elif not os.access(omc, os.X_OK):
        read.append("This Dynawo does not include OpenModelica: choose a version distributed with it (\"omc\")")
    else:
        version = _omc_version(omc, os.path.getmtime(omc), root, omc_home)
        if version is None:
            read.append("The OpenModelica compiler of this Dynawo does not start")
        elif _numbers(version)[:2] < MIN_OMC_VERSION:
            read.append(f"Model Assembly needs Dynawo {needed} or later: this one includes OpenModelica {version}, "
                        "which does not support it")
    if not os.path.isfile(os.path.join(library_dir, "Dynawo", "package.mo")):
        read.append("This Dynawo does not include its Modelica library (ddb/Dynawo)")

    compile_: list[str] = []
    if re.search(r"\s", root):
        compile_.append("Dynawo does not compile models when the path of its folder has a space")
    for relative in (("bin", "launcher"), ("sbin", "generate-preassembled"), ("sbin", "dumpModel")):
        if not os.path.exists(os.path.join(root, *relative)):
            compile_.append(f"This Dynawo does not include {'/'.join(relative)}")
    for tools in (("g++", "c++"), ("cmake",), ("python3", "python")):
        if not any(shutil.which(t) for t in tools):
            compile_.append(f"{tools[0]} is not installed on this machine")
    return Toolchain(root, omc_home, version, library_dir, tuple(read), tuple(compile_))
