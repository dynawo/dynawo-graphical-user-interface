#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Compiles an assembly with a Dynawo, in a temporary folder, and adds it to its ddb."""

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable

from backend.added_models import AddModelError, add_model
from backend.model_assembly import Assembly, to_xml
from backend.modelica_inspector import ModelicaFolder, OmcMessage
from backend.modelica_toolchain import Toolchain

_TIMEOUT = 3600.0  # seconds
_MAX_ERRORS = 20

# State of a compilation.
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"

# Stages, in order.
PREPARING = "preparing"
TRANSLATING = "translating"  # Modelica to C++
COMPILING = "compiling"  # C++
DESCRIBING = "describing"  # .desc.xml
ADDING = "adding"
_STAGES = (PREPARING, TRANSLATING, COMPILING, DESCRIBING, ADDING)

_SOURCES = (".mo", ".extvar", ".mandatoryParam", ".order")

_OMC_ERROR = re.compile(r'^"?(?:\[(?P<file>[^\]]*?):(?P<line>\d+):(?P<column>\d+)-\d+:\d+:\w+\] )?Error: (?P<text>.*)$',
                        re.MULTILINE)
_CPP_ERROR = re.compile(r"^(?P<file>[^\s:][^:\n]*):(?P<line>\d+):(?P<column>\d+): (?:fatal )?error: (?P<text>.*)$",
                        re.MULTILINE)
_LINK_ERROR = re.compile(r"^.*(?:undefined reference to|undefined symbol:).*$", re.MULTILINE)
_CMAKE_ERROR = re.compile(r"^CMake Error.*:\s*\n\s*(?P<text>\S.*)$", re.MULTILINE)

# Errors OMC also gives when it succeeds.
_OMC_NOISE = re.compile(
    r"Type mismatch for positional argument|Function parameter \S+ was not given|Derivative of expression|"
    r"Internal error Failed to solve|has neither value nor start value|translateModel not found|"
    r"could not be translated")


# ── Environment ──────────────────────────────────────────────────────────────

def compile_environment(tools: Toolchain, commands: str) -> dict[str, str]:
    """Environment of Dynawo's compiler; `commands`: folder of the commands replaced."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("DYNAWO_")}
    for name in ("INSTALL_DIR", "ADEPT_INSTALL_DIR", "SUITESPARSE_INSTALL_DIR", "SUNDIALS_INSTALL_DIR",
                 "LIBIIDM_INSTALL_DIR", "XERCESC_INSTALL_DIR", "LIBXML_HOME", "BOOST_HOME"):
        env[f"DYNAWO_{name}"] = tools.root
    env.update({
        "DYNAWO_INSTALL_OPENMODELICA": tools.omc_home,
        "DYNAWO_OPENMODELICA_VERSION": (tools.omc_version or "").replace(".", "_"),
        "DYNAWO_LIBIIDM_EXTENSIONS": os.path.join(tools.root, "lib"),
        "DYNAWO_LOCALE": "en_GB",
        "DYNAWO_USE_XSD_VALIDATION": "false",
        "DYNAWO_PYTHON_COMMAND": sys.executable,
        "OPENMODELICAHOME": tools.omc_home,
        "PYTHONDONTWRITEBYTECODE": "1",
        "LC_ALL": "C.UTF-8",
        "PATH": os.pathsep.join([commands, os.path.join(tools.omc_home, "bin"), os.path.join(tools.root, "sbin"),
                                 env.get("PATH", "")]),
        "LD_LIBRARY_PATH": os.pathsep.join(
            p for p in (os.path.join(tools.root, "lib"), env.get("LD_LIBRARY_PATH", "")) if p),
    })
    return env


def write_cmake_command(folder: str) -> None:
    """A cmake using the Boost of Dynawo, not the one the machine may have."""
    path = os.path.join(folder, "cmake")
    cmake = shlex.quote(shutil.which("cmake") or "cmake")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f'#!/bin/sh\nfor a in "$@"; do case "$a" in\n'
                 f'  -B*) exec {cmake} -DBoost_NO_BOOST_CMAKE=ON "$@";;\nesac; done\nexec {cmake} "$@"\n')
    os.chmod(path, 0o755)


# ── Sources ──────────────────────────────────────────────────────────────────

def _copy_sources(source: str, target: str) -> None:
    for folder, folders, files in os.walk(source):
        folders[:] = [f for f in folders if not f.startswith(".")]
        destination = os.path.join(target, os.path.relpath(folder, source))
        os.makedirs(destination, exist_ok=True)
        for file in files:
            if file.endswith(_SOURCES):
                shutil.copyfile(os.path.join(folder, file), os.path.join(destination, file))


def copy_models(folder: ModelicaFolder, extra: tuple[str, ...], default_library_dir: str,
                work: str) -> tuple[list[str], dict[str, str]]:
    """Copy the models that are not in the library of the Dynawo: (options of
    generate-preassembled, original folder by copy). `extra`: the files loaded."""
    options, origins = [], {}
    if folder.library_dir != default_library_dir:
        library = os.path.join(work, "library")
        _copy_sources(os.path.join(folder.library_dir, "Dynawo"), os.path.join(library, "Dynawo"))
        options += ["--use-standard-modelica-models", "false", "--recursive-modelica-models-dir", library]
        origins[library] = folder.library_dir
    if extra:
        models = os.path.join(work, "models")
        os.makedirs(models)
        for file in extra:
            parent, name = os.path.split(file)
            if name == "package.mo":
                origins[models], package = os.path.split(parent)
                _copy_sources(parent, os.path.join(models, package))
                continue
            origins[models] = parent
            for extension in (".mo", ".extvar", ".mandatoryParam"):
                source = os.path.splitext(file)[0] + extension
                if os.path.isfile(source):
                    shutil.copy(source, models)
        options += ["--recursive-modelica-models-dir", models]
    return options, origins


# ── Errors ───────────────────────────────────────────────────────────────────

def _located(match: re.Match, generated: str, prefix: str = "") -> OmcMessage:
    text = prefix + match["text"].replace('\\"', '"').strip().rstrip('"').strip()
    file = match["file"]
    if not file or os.path.abspath(file).startswith(generated):
        return OmcMessage(text)
    return OmcMessage(text, file, int(match["line"]), int(match["column"]))


def read_errors(log: str, generated: str) -> list[OmcMessage]:
    """Why a compilation failed; `generated`: folder of the files not written by the user."""
    command = list(re.finditer(r"^Executing command : (.*)$", log, re.MULTILINE))
    last = log[command[-1].start():] if command else log
    ran = command[-1][1] if command else ""
    errors: list[OmcMessage] = []
    if ran.startswith("omcDynawo"):
        prefix = "INIT models: " if ran.split(".mos")[0].endswith("_INIT") else ""
        found = [m for m in _OMC_ERROR.finditer(last)]
        errors = [_located(m, generated, prefix) for m in found if not _OMC_NOISE.search(m["text"])]
        errors = errors or [_located(m, generated, prefix) for m in found if "has neither value" in m["text"]]
    else:
        errors = [_located(m, generated) for m in _CPP_ERROR.finditer(last)]
        errors += [OmcMessage(m["text"].strip()) for m in _CMAKE_ERROR.finditer(last)]
        errors += [OmcMessage(m[0].strip()) for m in _LINK_ERROR.finditer(last)]
    if not errors:
        lines = [line.strip() for line in last.splitlines() if line.strip()]
        errors = [OmcMessage(lines[-1])] if lines else []
    return list(dict.fromkeys(errors))[:_MAX_ERRORS]


def stage_of_failure(log: str) -> str:
    """Stage in which generate-preassembled stopped."""
    commands = re.findall(r"^Executing command : (\S+)", log, re.MULTILINE)
    if any(c == "cmake" for c in commands):
        return COMPILING
    return TRANSLATING if "omcDynawo" in commands else PREPARING


# ── Compilation ──────────────────────────────────────────────────────────────

class _Stopped(Exception):
    """Cancelled."""


class _Failure(Exception):
    def __init__(self, message: str, errors: list[OmcMessage] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or []


class Compilation:
    """One compilation, in a thread of its own. `extra`: the files of the folder
    that were loaded. `on_added`: called with the copies of the user's models and
    of the library replacing the one of the Dynawo, None without them."""

    def __init__(self, tools: Toolchain, assembly: Assembly, folder: ModelicaFolder, extra: tuple[str, ...] = (),
                 replace: bool = False, on_end: Callable[[], None] | None = None,
                 on_added: Callable[[str | None, str | None], None] | None = None) -> None:
        self.tools, self.assembly, self.folder, self.extra = tools, assembly, folder, extra
        self.replace = replace
        self.state, self.stage = RUNNING, PREPARING
        self.message: str | None = None
        self.errors: list[OmcMessage] = []
        self.log = ""
        self._on_end, self._on_added = on_end, on_added
        self._origins: dict[str, str] = {}
        self._started = time.monotonic()
        self._ended: float | None = None
        self._cancelled = False
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout)

    @property
    def running(self) -> bool:
        return self.state == RUNNING

    def cancel(self) -> None:
        """Stop the compilation; without effect once the model is being added."""
        with self._lock:
            self._cancelled = True
            self._kill()

    def to_dict(self) -> dict:
        return {"name": self.assembly.name, "dynawo": self.tools.root, "state": self.state, "stage": self.stage,
                "stages": list(_STAGES), "elapsed": round((self._ended or time.monotonic()) - self._started, 1),
                "message": self.message, "errors": [e.to_dict() for e in self.errors]}

    def _kill(self) -> None:
        if self._process is not None and self._process.poll() is None:
            try:
                os.killpg(self._process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def _run(self) -> None:
        state = FAILED
        try:
            with tempfile.TemporaryDirectory(prefix="dynawo_gui_", ignore_cleanup_errors=True) as work:
                self._compile(os.path.realpath(work))
            state = SUCCEEDED
        except _Stopped:
            state = CANCELLED
        except _Failure as exc:
            self.message, self.errors = str(exc), exc.errors
        except (AddModelError, OSError) as exc:
            self.message = str(exc)
        except Exception as exc:
            self.message = f"Unexpected error: {exc}"
        finally:
            self._ended = time.monotonic()
            self.state = state
            if self._on_end:
                self._on_end()

    def _compile(self, work: str) -> None:
        name = self.assembly.name
        commands, output = os.path.join(work, "commands"), os.path.join(work, "output")
        os.makedirs(commands)
        os.makedirs(output)
        write_cmake_command(commands)
        options, self._origins = copy_models(self.folder, self.extra, self.tools.library_dir, work)
        assembly_file = os.path.join(work, f"{name}.xml")
        with open(assembly_file, "wb") as fh:
            fh.write(to_xml(self.assembly))

        env = compile_environment(self.tools, commands)
        build = os.path.join(output, name)
        library = os.path.join(output, f"{name}.so")
        code, log = self._execute(
            [os.path.join(self.tools.root, "bin", "launcher"), "--generate-preassembled", "--model-list", assembly_file,
             "--output-dir", output, *options], work, env, lambda: self._follow(build, name))
        if code != 0 or not os.path.isfile(library):
            self.stage = stage_of_failure(log)
            raise _Failure("The model cannot be compiled", read_errors(log, output))

        self.stage = DESCRIBING
        description = os.path.join(output, f"{name}.desc.xml")
        code, log = self._execute([os.path.join(self.tools.root, "sbin", "dumpModel"), "-m", library, "-o", description],
                                  work, env)
        if code != 0 or not os.path.isfile(description):
            raise _Failure("The compiled model cannot be loaded", read_errors(log, output))

        with self._lock:
            if self._cancelled:
                raise _Stopped
            self.stage = ADDING
        add_model(self.tools.library_dir, name, output, self.replace)
        if self._on_added:
            models, replaced = os.path.join(work, "models"), os.path.join(work, "library")
            try:
                self._on_added(models if os.path.isdir(models) else None, replaced if os.path.isdir(replaced) else None)
            except Exception as exc:
                self.message = f"The model was added, but its sources were not saved: {exc}"

    def _follow(self, build: str, name: str) -> None:
        """Stage from the files made so far: the log only comes at the end."""
        if os.path.exists(os.path.join(build, "CMakeLists.txt")):
            self.stage = COMPILING
        elif os.path.exists(os.path.join(build, f"compileModelicaToC-{name}.mos")):
            self.stage = TRANSLATING

    def _execute(self, command: list[str], work: str, env: dict[str, str],
                 follow: Callable[[], None] = lambda: None) -> tuple[int, str]:
        path = os.path.join(work, "log")
        with open(path, "wb") as output:
            with self._lock:
                if self._cancelled:
                    raise _Stopped
                # A session of its own, to stop the compilers it starts as well.
                self._process = process = subprocess.Popen(command, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                                           stdout=output, stderr=subprocess.STDOUT,
                                                           start_new_session=True)
            while True:
                try:
                    process.wait(0.2)
                    break
                except subprocess.TimeoutExpired:
                    follow()
                    if time.monotonic() - self._started > _TIMEOUT:
                        self._kill()
                        process.wait()
                        raise _Failure(f"Stopped after {_TIMEOUT / 60:.0f} minutes") from None
        with open(path, encoding="utf-8", errors="replace") as fh:
            log = fh.read()
        for copy, origin in self._origins.items():
            log = log.replace(copy + os.sep, origin.rstrip(os.sep) + os.sep)
        self.log += log
        with self._lock:
            if self._cancelled:
                raise _Stopped
        return process.returncode, log
