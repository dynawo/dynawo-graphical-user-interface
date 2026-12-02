#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/modelica_toolchain.py."""

import os

import pytest

from backend.modelica_toolchain import omc_environment, toolchain


@pytest.fixture
def install(tmp_path, monkeypatch):
    """A Dynawo install with an OMC of the given version (None: without OMC)."""
    monkeypatch.setattr("backend.modelica_toolchain.shutil.which", lambda tool: f"/usr/bin/{tool}")

    def _install(version: str | None, library: bool = True, launcher: bool = True) -> str:
        root = tmp_path / f"dynawo_{version}_{library}_{launcher}"
        (root / "bin").mkdir(parents=True)
        (root / "sbin").mkdir()
        if version is not None:
            omc = root / "OpenModelica" / "bin" / "omc"
            omc.parent.mkdir(parents=True)
            omc.write_text(f"#!/bin/sh\necho 'OMCompiler v{version}'\n")
            os.chmod(omc, 0o755)
        if library:
            (root / "ddb" / "Dynawo").mkdir(parents=True)
            (root / "ddb" / "Dynawo" / "package.mo").write_text("package Dynawo end Dynawo;")
        if launcher:
            (root / "bin" / "launcher").write_text("")
            (root / "sbin" / "generate-preassembled").write_text("")
            (root / "sbin" / "dumpModel").write_text("")
        return str(root / "dynawo.sh")
    return _install


def test_complete_install_reads_and_compiles(install):
    tools = toolchain(install("1.24.5"))
    assert (tools.omc_version, tools.can_read, tools.can_compile) == ("1.24.5", True, True)


def test_space_in_the_path_of_the_dynawo(install, tmp_path):
    (tmp_path / "a b").symlink_to(os.path.dirname(install("1.24.5")))
    tools = toolchain(str(tmp_path / "a b" / "dynawo.sh"))
    assert tools.can_read and not tools.can_compile and "space" in tools.compile_problems[0]


def test_install_without_omc(install):
    tools = toolchain(install(None))
    assert not tools.can_read and not tools.can_compile
    assert "does not include OpenModelica" in tools.read_problems[0]


def test_omc_too_old_is_refused_with_its_version(install):
    tools = toolchain(install("1.13.2"))
    assert not tools.can_read and not tools.can_compile
    assert "needs Dynawo 2.0.0 or later" in tools.read_problems[0] and "1.13.2" in tools.read_problems[0]


@pytest.mark.parametrize("version,refused", [("1.8.0 (rev:v1.8-abc)", True), ("2.0.0 (rev:-)", False), ("2.1.0", False),
                                             (None, False)])
def test_dynawo_before_2_0_0_is_refused(install, monkeypatch, version, refused):
    def read(exe):
        if version is None:
            raise RuntimeError("no version")
        return version
    monkeypatch.setattr("backend.association_generate.read_dynawo_version", read)
    tools = toolchain(install("1.24.5"))
    assert tools.can_read is not refused
    if refused:
        assert tools.read_problems == ("Model Assembly needs Dynawo 2.0.0 or later: earlier versions do not support it "
                                       "(this one is 1.8.0)",)


def test_install_without_library(install):
    assert not toolchain(install("1.24.5", library=False)).can_read


def test_missing_compilation_tools_do_not_prevent_reading(install, monkeypatch):
    monkeypatch.setattr("backend.modelica_toolchain.shutil.which", lambda tool: None)
    tools = toolchain(install("1.24.5", launcher=False))
    assert tools.can_read and not tools.can_compile
    assert any("cmake" in p for p in tools.compile_problems)
    assert any("bin/launcher" in p for p in tools.compile_problems)


def test_omc_environment_ignores_another_openmodelica(monkeypatch):
    monkeypatch.setenv("OPENMODELICAHOME", "/opt/other")
    assert omc_environment("/dyn", "/dyn/OpenModelica")["OPENMODELICAHOME"] == "/dyn/OpenModelica"
