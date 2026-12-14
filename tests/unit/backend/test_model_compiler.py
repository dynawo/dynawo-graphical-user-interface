#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/model_compiler.py, with a compiler that is a script."""

import os
import subprocess
import time

import pytest

from backend.added_models import added_names
from backend.model_assembly import Assembly, Unit
from backend.model_compiler import (
    Compilation,
    compile_environment,
    copy_models,
    read_errors,
    stage_of_failure,
    write_cmake_command,
)
from backend.modelica_inspector import ModelicaFolder, OmcMessage
from tests.fake_compiler import make_fake_compiler

ASSEMBLY = Assembly("New", [Unit("gen", "Dynawo.Gen")])


def _compile(tools, folder=None, **options) -> Compilation:
    compilation = Compilation(tools, ASSEMBLY, folder or ModelicaFolder(tools.library_dir, tools.library_dir), **options)
    compilation.start()
    return compilation


def _wait(condition, seconds: float = 5.0) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "too long"
        time.sleep(0.02)


# ── Compilation ──────────────────────────────────────────────────────────────

def test_model_is_compiled_and_added(tmp_path):
    ended = []
    tools = make_fake_compiler(tmp_path / "dynawo")
    compilation = _compile(tools, on_end=lambda: ended.append(True))
    compilation.join(10)
    assert (compilation.state, compilation.stage, compilation.message) == ("succeeded", "adding", None)
    assert added_names(tools.library_dir) == {"New"} and ended == [True]
    assert "--generate-preassembled" in (tmp_path / "dynawo" / "called").read_text()
    assert "omcDynawo" in compilation.log


def test_failure_gives_its_stage_and_errors_and_adds_nothing(tmp_path):
    error = "echo '[/user/My.mo:3:5-3:9:writable] Error: Variable x not found in scope My.'; exit 3"
    tools = make_fake_compiler(tmp_path / "dynawo", error)
    compilation = _compile(tools)
    compilation.join(10)
    assert (compilation.state, compilation.stage) == ("failed", "translating")
    assert compilation.errors == [OmcMessage("Variable x not found in scope My.", "/user/My.mo", 3, 5)]
    assert os.listdir(tools.library_dir) == ["Dynawo"]


def test_exit_code_0_without_a_library_is_a_failure(tmp_path):
    compilation = _compile(make_fake_compiler(tmp_path / "dynawo", "exit 0"))
    compilation.join(10)
    assert compilation.state == "failed"


def test_library_that_cannot_be_loaded_is_not_added(tmp_path):
    tools = make_fake_compiler(tmp_path / "dynawo", before_dump="echo 'New.so: undefined symbol: foo'; exit 1")
    compilation = _compile(tools)
    compilation.join(10)
    assert (compilation.state, compilation.stage) == ("failed", "describing")
    assert compilation.errors == [OmcMessage("New.so: undefined symbol: foo")]
    assert not added_names(tools.library_dir)


def test_stage_follows_the_files_written(tmp_path):
    steps = tmp_path / "steps"
    steps.mkdir()
    wait = lambda step: f'while [ ! -e "{steps}/{step}" ]; do sleep 0.05; done; '
    tools = make_fake_compiler(tmp_path / "dynawo", 'mkdir "$out/$name"; touch "$out/$name/compileModelicaToC-$name.mos"; '
                               + wait("1") + 'touch "$out/$name/CMakeLists.txt"; ' + wait("2"))
    compilation = _compile(tools)
    _wait(lambda: compilation.stage == "translating")
    (steps / "1").touch()
    _wait(lambda: compilation.stage == "compiling")
    assert compilation.to_dict()["state"] == "running"
    (steps / "2").touch()
    compilation.join(10)
    assert compilation.state == "succeeded"


def test_cancel_stops_the_commands_started_by_the_compiler(tmp_path):
    pid = tmp_path / "pid"
    tools = make_fake_compiler(tmp_path / "dynawo", f'sleep 60 & echo $! > "{pid}"; wait')
    compilation = _compile(tools)
    _wait(lambda: pid.exists() and pid.read_text().strip())
    compilation.cancel()
    compilation.join(10)
    assert compilation.state == "cancelled" and os.listdir(tools.library_dir) == ["Dynawo"]
    _wait(lambda: subprocess.run(["ps", "-o", "stat=", "-p", pid.read_text().strip()], capture_output=True,
                                 text=True).stdout.strip() in ("", "Z"))


def test_cancel_before_it_starts(tmp_path):
    tools = make_fake_compiler(tmp_path / "dynawo")
    compilation = Compilation(tools, ASSEMBLY, ModelicaFolder(tools.library_dir, tools.library_dir))
    compilation.cancel()
    compilation.start()
    compilation.join(10)
    assert compilation.state == "cancelled" and not (tmp_path / "dynawo" / "called").exists()


def test_compilation_too_long_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.model_compiler._TIMEOUT", 0.3)
    compilation = _compile(make_fake_compiler(tmp_path / "dynawo", "exec sleep 60"))
    compilation.join(10)
    assert compilation.state == "failed" and "Stopped after" in compilation.message


def test_name_taken_during_the_compilation(tmp_path):
    tools = make_fake_compiler(tmp_path / "dynawo", 'touch "$DYNAWO_INSTALL_DIR/ddb/New.so"')
    compilation = _compile(tools)
    compilation.join(10)
    assert (compilation.state, compilation.stage) == ("failed", "adding")
    assert "choose another name" in compilation.message


# ── Sources ──────────────────────────────────────────────────────────────────

def test_library_of_the_dynawo_is_used_where_it_is(tmp_path):
    assert copy_models(ModelicaFolder("/d/ddb", "/d/ddb"), (), "/d/ddb", str(tmp_path)) == ([], {})


def test_own_models_are_copied_with_their_files(tmp_path):
    own, work = tmp_path / "my models", tmp_path / "work"
    (own / "Pkg").mkdir(parents=True)
    work.mkdir()
    for file in ("Mine.mo", "Mine.extvar", "Mine.mandatoryParam", "Broken.mo", "notes.txt",
                 "Pkg/package.mo", "Pkg/package.order", "Pkg/In.mo", "Pkg/In.extvar", "Pkg/big.csv"):
        (own / file).write_text("")
    folder = ModelicaFolder(str(own), "/d/ddb", (str(own / "Broken.mo"), str(own / "Mine.mo")))
    options, origins = copy_models(folder, (str(own / "Mine.mo"), str(own / "Pkg" / "package.mo")), "/d/ddb", str(work))
    models = work / "models"
    assert options == ["--recursive-modelica-models-dir", str(models)] and origins == {str(models): str(own)}
    assert sorted(str(p.relative_to(models)) for p in models.rglob("*") if p.is_file()) == [
        "Mine.extvar", "Mine.mandatoryParam", "Mine.mo",
        "Pkg/In.extvar", "Pkg/In.mo", "Pkg/package.mo", "Pkg/package.order"]


def test_folder_that_is_a_package(tmp_path):
    package = tmp_path / "Pkg"
    package.mkdir()
    (package / "package.mo").write_text("")
    _, origins = copy_models(ModelicaFolder(str(package), "/d/ddb", (str(package / "package.mo"),)),
                             (str(package / "package.mo"),), "/d/ddb", str(tmp_path / "work"))
    assert (tmp_path / "work" / "models" / "Pkg" / "package.mo").exists()
    assert list(origins.values()) == [str(tmp_path)]


def test_another_library_replaces_the_one_of_the_dynawo(tmp_path):
    library = tmp_path / "lib"
    (library / "Dynawo").mkdir(parents=True)
    (library / "Dynawo" / "package.mo").write_text("")
    options, _ = copy_models(ModelicaFolder(str(library), str(library)), (), "/d/ddb", str(tmp_path / "work"))
    assert options[:2] == ["--use-standard-modelica-models", "false"]
    assert os.path.isfile(os.path.join(options[3], "Dynawo", "package.mo"))


def test_errors_are_located_in_the_files_of_the_user(tmp_path):
    own = tmp_path / "own"
    own.mkdir()
    (own / "Mine.mo").write_text("")
    tools = make_fake_compiler(tmp_path / "dynawo", 'echo "[$7/Mine.mo:2:1-2:5:writable] Error: Wrong."; exit 3')
    compilation = _compile(tools, ModelicaFolder(str(own), tools.library_dir, (str(own / "Mine.mo"),)),
                           extra=(str(own / "Mine.mo"),))
    compilation.join(10)
    assert compilation.errors == [OmcMessage("Wrong.", str(own / "Mine.mo"), 2, 1)]


# ── Environment ──────────────────────────────────────────────────────────────

def test_environment_is_the_one_of_the_chosen_dynawo(tmp_path, monkeypatch):
    monkeypatch.setenv("DYNAWO_DDB_DIR", "/another/ddb")
    tools = make_fake_compiler(tmp_path / "dynawo")
    env = compile_environment(tools, "/commands")
    assert "DYNAWO_DDB_DIR" not in env and env["DYNAWO_INSTALL_DIR"] == tools.root
    assert env["DYNAWO_OPENMODELICA_VERSION"] == "1_24_5"
    assert env["PATH"].split(os.pathsep)[:2] == ["/commands", os.path.join(tools.omc_home, "bin")]


def test_cmake_uses_the_boost_of_dynawo_at_the_configuration_only(tmp_path, monkeypatch):
    real = tmp_path / "real cmake"
    real.write_text('#!/bin/sh\necho "$@"\n')
    real.chmod(0o755)
    monkeypatch.setattr("backend.model_compiler.shutil.which", lambda _: str(real))
    write_cmake_command(str(tmp_path))
    run = lambda *a: subprocess.run([str(tmp_path / "cmake"), *a], capture_output=True, text=True).stdout.strip()
    assert run("-B/build", "-H/src") == "-DBoost_NO_BOOST_CMAKE=ON -B/build -H/src"
    assert run("--build", "/build") == "--build /build"


# ── Errors ───────────────────────────────────────────────────────────────────

def test_errors_omc_also_gives_when_it_succeeds_are_left_out():
    log = """Executing command : omcDynawo compileModelicaToC-New.mos
[/l/Complex.mo:105:10-105:31:writable] Error: Type mismatch for positional argument 1 in f(c1=c). The argument has type:
[/o/B.mo:203:7-203:147:writable] Error: Derivative of expression \\"der(x)\\" w.r.t. \\"x\\" is non-existent.
{"[/w/New/New-tmp.mo:6:3-6:41:writable] Error: Variable a.b not found in scope New.", "TRANSLATION", "Error", "5"}
"[/w/New/New-tmp.mo:6:3-6:41:writable] Error: Variable a.b not found in scope New.
"[/w/New/New-tmp.mo:6:3-6:41:writable] Error: Variable a.b not found in scope New."
failed to compile : New.so => exit ( DYNCompiler.cpp:385 )
"""
    assert read_errors(log, "/w") == [OmcMessage("Variable a.b not found in scope New.")]


def test_errors_of_the_init_models_say_so():
    log = ("Executing command : omcDynawo compileModelicaToC-New.mos\nError: Of the first command.\n"
           "Executing command : omcDynawo compileModelicaToC-New_INIT.mos\n"
           "Error: Too few equations, under-determined system.\n"
           "Error: Internal error SimCode DAEmode: The model New_INIT could not be translated\n")
    assert read_errors(log, "/w") == [OmcMessage("INIT models: Too few equations, under-determined system.")]


def test_parameters_without_value_when_there_is_nothing_else():
    log = ("Executing command : omcDynawo compileModelicaToC-New.mos\n"
           "[/u/M.mo:4:1-4:9:writable] Error: Parameter k has neither value nor start value, and is fixed\n")
    assert [e.message for e in read_errors(log, "/w")] == ["Parameter k has neither value nor start value, and is fixed"]


@pytest.mark.parametrize("output,message", [
    ("/w/New/New_Dyn.cpp:12:5: error: 'x' was not declared", "'x' was not declared"),
    ("CMake Error at /usr/share/cmake/FindBoost.cmake:610 (find_package):\n  Could not find Boost", "Could not find Boost"),
    ("New_Dyn.cpp:(.text+0x1): undefined reference to `foo'", "New_Dyn.cpp:(.text+0x1): undefined reference to `foo'"),
    ("something else went wrong", "something else went wrong"),
])
def test_errors_of_the_cpp_compiler(output, message):
    log = f"Executing command : omcDynawo x.mos\nExecuting command : cmake -B/w/New -H/d\n{output}\n"
    assert [e.message for e in read_errors(log, "/w")] == [message]
    assert stage_of_failure(log) == "compiling"


def test_empty_log():
    assert read_errors("", "/w") == [] and stage_of_failure("") == "preparing"
