#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Adds an assembly to a Dynawo source tree: its XML, and its line in the
CMakeLists of the preassembled models. The models it uses are only checked."""

import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date

from lxml import etree

from backend.extvar_file import read_extvar
from backend.model_assembly import Assembly, is_identifier, read_assemblies, to_xml
from backend.model_files import file_token, read_mandatory
from backend.modelica_inspector import InspectorError, ModelicaInspector

_LISTED = "MODELICA_PREASSEMBLED_MODELS"
_FOLDER = "PreassembledModels"

# Where the Modelica models are, from a folder of the tree.
_INSIDE = ("", "Modelica", "Models/Modelica", "sources/Models/Modelica", "dynawo/sources/Models/Modelica")

_LICENCE = """
    Copyright (c) {year}, RTE (http://www.rte-france.com)
    See AUTHORS.txt
    All rights reserved.
    This Source Code Form is subject to the terms of the Mozilla Public
    License, v. 2.0. If a copy of the MPL was not distributed with this
    file, you can obtain one at http://mozilla.org/MPL/2.0/.
    SPDX-License-Identifier: MPL-2.0

    This file is part of Dynawo, a hybrid C++/Modelica open source suite
    of simulation tools for power systems.
"""


class SourcesError(Exception):
    """The sources cannot be used or written."""


class SourcesConflict(SourcesError):
    """A file changed since it was read."""


# ── Tree ─────────────────────────────────────────────────────────────────────

def _not_sources(path: str) -> str:
    """Why `path` is not in Dynawo sources."""
    if os.path.isfile(os.path.join(path, "Dynawo", "package.mo")) or os.path.basename(path) == "Dynawo":
        what = "a Modelica library (e.g. the ddb folder of an installed Dynawo)"
    elif os.path.isfile(os.path.join(path, "dynawo.sh")):
        what = "an installed Dynawo"
    else:
        return (f"No Dynawo sources in {path}: choose the folder of a Dynawo git clone "
                "(it holds dynawo/sources/Models/Modelica), or any folder in it")
    return f"{path} is {what}, not Dynawo sources: choose the folder of a Dynawo git clone, or any folder in it"


def find_sources(path: str) -> str:
    """The folder holding the Modelica models of the tree `path` is in, or is the top of."""
    path = os.path.abspath(path)
    tried = path
    while True:
        # Above `path`, only the top of a clone is sure to be the tree `path` is in.
        for inside in _INSIDE if tried == path or os.path.exists(os.path.join(tried, ".git")) else ("",):
            folder = os.path.normpath(os.path.join(tried, inside))
            if os.path.isfile(os.path.join(folder, _FOLDER, "CMakeLists.txt")) and \
                    os.path.isfile(os.path.join(folder, "Dynawo", "package.mo")):
                return folder
        if os.path.dirname(tried) == tried:
            raise SourcesError(_not_sources(path))
        tried = os.path.dirname(tried)


def sources_of(exe: str) -> str | None:
    """The sources a Dynawo was built from, when it is in them (e.g. their deploy folder)."""
    try:
        return find_sources(os.path.dirname(os.path.abspath(exe)))
    except SourcesError:
        return None


def sources_version(modelica: str) -> str | None:
    """Version of the sources, e.g. 2.0.0."""
    cmake = os.path.join(modelica, "..", "..", "..", "CMakeLists.txt")
    try:
        with open(cmake, encoding="utf-8", errors="replace") as fh:
            found = dict(re.findall(r"set\(DYNAWO_VERSION_(MAJOR|MINOR|PATCH)\s+(\d+)\s*\)", fh.read()))
    except OSError:
        return None
    return ".".join(found[p] for p in ("MAJOR", "MINOR", "PATCH")) if len(found) == 3 else None


# ── Files to write ───────────────────────────────────────────────────────────

def source_xml(assembly: Assembly, description: str = "", year: int | None = None) -> bytes:
    """The XML of an assembly with the licence, and its description."""
    root = etree.fromstring(to_xml(assembly), etree.XMLParser(remove_blank_text=True))
    root.addprevious(etree.Comment(_LICENCE.format(year=year or date.today().year)))
    text = re.sub(r"-{2,}", "-", " ".join(description.split())).rstrip("-")
    if text:
        root.insert(0, etree.Comment(f" {text} "))
    return etree.tostring(root.getroottree(), pretty_print=True, xml_declaration=True, encoding="UTF-8")


def _common(a: str, b: str) -> int:
    return len(os.path.commonprefix([a, b]))


# Order of the files of a model in a list.
_EXTENSIONS = (".mo", ".extvar", ".mandatoryParam")


def _key(name: str) -> tuple[str, int]:
    """What a list of files is ordered by: the model, then the kind of file."""
    stem, extension = os.path.splitext(name)
    return stem.lower(), _EXTENSIONS.index(extension) if extension in _EXTENSIONS else 0


def _place(names: list[str], name: str) -> int:
    """Where to insert a name in a list that is roughly in alphabetical order:
    between two names around it, the closest ones."""
    wanted, best, score = _key(name), len(names), (-1, False)
    for i in range(len(names) + 1):
        before = _key(names[i - 1]) if i else ("", 0)
        after = _key(names[i]) if i < len(names) else None
        if before < wanted and (after is None or wanted < after):
            closeness = max(_common(before[0], wanted[0]), _common(after[0] if after else "", wanted[0]))
            # With the other files of the same model.
            closeness += 1000 * ((before[0] == wanted[0]) + (after is not None and after[0] == wanted[0]))
            found = (closeness, 0 < i < len(names))
            if found >= score:
                best, score = i, found
    return best


@dataclass
class Change:
    content: str
    line: int | None  # of the line added, from 0; None when the name is already listed
    text: str = ""

    def context(self) -> list[dict]:
        """The lines around the one added."""
        if self.line is None:
            return []
        lines = self.content.splitlines()
        return [{"text": lines[i], "added": i == self.line}
                for i in range(max(0, self.line - 3), min(len(lines), self.line + 4))]


def _entry(line: str) -> list[str]:
    return line.split("#")[0].split()


def _insert(head: str, lines: list[str], tail: str, name: str, what: str) -> Change:
    """Insert a name in lines holding one each, between `head` and `tail`."""
    if any(name in _entry(line) for line in lines):
        return Change(head + "".join(lines) + tail, None)
    entries = [(i, _entry(line)[0]) for i, line in enumerate(lines) if _entry(line)]
    if not entries or any(len(_entry(line)) > 1 for line in lines):
        raise SourcesError(f"{what} does not have one name per line")
    place = _place([n for _, n in entries], name)
    at, like = (entries[place][0],) * 2 if place < len(entries) else (entries[-1][0] + 1, entries[-1][0])
    end = "\r\n" if lines[like].endswith("\r\n") else "\n"
    before = head + "".join(lines[:at])
    if before and not before.endswith("\n"):
        before += end
    added = re.match(r"[ \t]*", lines[like]).group() + name
    return Change(f"{before}{added}{end}{''.join(lines[at:])}{tail}", before.count("\n"), added)


def add_to_list(content: str, variable: str, name: str) -> Change:
    """A CMakeLists with a name in the list of a variable."""
    block = re.search(rf"^[ \t]*set\(\s*{variable}\b(?P<list>(?:[^)#]|#[^\n]*)*)\)", content, re.MULTILINE)
    if not block:
        raise SourcesError(f"No list {variable} in the CMakeLists.txt")
    start, end = block.span("list")
    return _insert(content[:start], content[start:end].splitlines(keepends=True), content[end:], name,
                   f"The list {variable}")


def add_to_cmake(content: str, name: str) -> Change:
    """The CMakeLists of the preassembled models with a model."""
    return add_to_list(content, _LISTED, f"{name}.xml")


def add_to_order(content: str, name: str) -> Change:
    """A package.order with a model."""
    return _insert("", content.splitlines(keepends=True), "", name, "The package.order")


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise SourcesError(f"{path} cannot be read: {getattr(exc, 'strerror', None) or exc}") from exc


# ── Models used ──────────────────────────────────────────────────────────────

def _words(path: str) -> set[str]:
    """Words of a CMakeLists or package.order, without comments."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return {w for line in fh for w in re.split(r"[\s()]+", line.split("#")[0]) if w}
    except OSError:
        return set()


def _same(a: str, b: str) -> bool:
    """Whether two files of a model say the same."""
    for extension, read in ((".extvar", read_extvar), (".mandatoryParam", read_mandatory)):
        if a.endswith(extension) and (content := read(a)) is not None:
            return content == read(b)

    def text(path: str) -> list[bytes]:
        with open(path, "rb") as fh:
            return fh.read().splitlines()
    try:
        return text(a) == text(b)
    except OSError:
        return False


@dataclass(frozen=True)
class Fix:
    """A name to add to a CMakeLists or a package.order."""
    path: str
    name: str

    @property
    def id(self) -> str:
        return f"{self.path}:{self.name}"

    def apply(self, content: str) -> Change:
        if os.path.basename(self.path) == "package.order":
            return add_to_order(content, self.name)
        return add_to_list(content, "MODEL_FILES", self.name)


@dataclass(frozen=True)
class SourceIssue:
    message: str
    fix: Fix | None = None  # what can be done for it here


def check_model(modelica: str, name: str, file: str | None) -> list[SourceIssue]:
    """What a model needs to be built with the sources; `file`: the .mo read by the page."""
    if name.startswith("Modelica."):
        return []  # comes with OpenModelica
    if not name.startswith("Dynawo."):
        return [SourceIssue(f"{name} is not in the Dynawo library: it has to be added to a package of it, and the "
                            "assembly to use its name there")]
    *packages, short = name.split(".")
    folder = os.path.join(modelica, *packages)
    relative = os.path.join(*packages)
    if not os.path.isfile(os.path.join(folder, f"{short}.mo")):
        return [SourceIssue(f"{relative}/{short}.mo is not in the sources")]
    issues = []
    cmake, order = os.path.join(folder, "CMakeLists.txt"), os.path.join(folder, "package.order")
    listed = _words(cmake)
    for extension in _EXTENSIONS:
        own, used = os.path.join(folder, short + extension), file and os.path.splitext(file)[0] + extension
        if os.path.isfile(own):
            if short + extension not in listed:
                issues.append(SourceIssue(f"{short}{extension} is not in {relative}/CMakeLists.txt",
                                          Fix(cmake, short + extension)))
            if used and os.path.isfile(used) and not _same(own, used):
                issues.append(SourceIssue(f"{relative}/{short}{extension} is not the one read on this page"))
        elif used and os.path.isfile(used):
            issues.append(SourceIssue(f"{relative}/{short}{extension} is not in the sources"))
    if short not in _words(order):
        issues.append(SourceIssue(f"{short} is not in {relative}/package.order", Fix(order, short)))
    while len(packages) > 1:
        child = packages.pop()
        parent = os.path.join(*packages)
        if child not in _words(os.path.join(modelica, parent, "CMakeLists.txt")):
            issues.append(SourceIssue(f"The folder {child} is not in {parent}/CMakeLists.txt"))
    return issues


def check_models(modelica: str, assembly: Assembly, inspector: ModelicaInspector) -> list[SourceIssue]:
    """What the models of an assembly, and those they extend, need to be built with the sources."""
    classes = inspector.classes()
    names: dict[str, None] = {}
    for name in (n for u in assembly.units for n in (u.model, u.init) if n):
        names[name] = None
        try:
            bases = inspector.model(name).bases
        except InspectorError:
            continue
        # Classes of their own file.
        names.update((b, None) for b in bases if b in classes
                     and os.path.basename(classes[b].file) == f"{b.rpartition('.')[2]}.mo")
    return list(dict.fromkeys(i for n in names
                              for i in check_model(modelica, n, classes[n].file if n in classes else None)))


# ── Plan ─────────────────────────────────────────────────────────────────────

@dataclass
class SourcesPlan:
    modelica: str
    xml_path: str
    xml: bytes
    xml_state: str  # new, same or different
    cmake_path: str
    cmake: Change
    issues: list[SourceIssue] = field(default_factory=list)
    fixes: dict[str, tuple[Fix, Change]] = field(default_factory=dict)  # those that can be made, by id
    contents: dict[str, str] = field(default_factory=dict)  # of the files of the fixes
    token: str = ""  # of what the files held

    def to_dict(self) -> dict:
        def fix(issue: SourceIssue) -> dict | None:
            made = self.fixes.get(issue.fix.id) if issue.fix else None
            return {"id": made[0].id, "path": made[0].path, "lines": made[1].context()} if made else None
        return {"modelica": self.modelica, "version": sources_version(self.modelica), "xml_path": self.xml_path,
                "xml": self.xml.decode("utf-8"), "xml_state": self.xml_state, "cmake_path": self.cmake_path,
                "cmake": self.cmake.context(), "token": self.token,
                "issues": [{"message": i.message, "fix": fix(i)} for i in self.issues]}


def _is(content: bytes, assembly: Assembly) -> bool:
    """Whether a file holds an assembly, whatever the order of its connections."""
    try:
        read = read_assemblies(content)
    except ValueError:
        return False
    if len(read) != 1 or read[0].left_out:
        return False
    ends = lambda connections: sorted(sorted(c.ends()) for c in connections)
    other = read[0].assembly
    return (other.name, other.units, ends(other.connects), ends(other.init_connects)) == \
        (assembly.name, assembly.units, ends(assembly.connects), ends(assembly.init_connects))


def make_plan(path: str, assembly: Assembly, description: str, inspector: ModelicaInspector) -> SourcesPlan:
    """What adding an assembly to the sources changes."""
    if not is_identifier(assembly.name):
        raise SourcesError(f"'{assembly.name}' is not a valid name")
    modelica = find_sources(path)
    xml_path = os.path.join(modelica, _FOLDER, f"{assembly.name}.xml")
    cmake_path = os.path.join(modelica, _FOLDER, "CMakeLists.txt")
    tokens = (file_token(xml_path), file_token(cmake_path))
    xml, state = source_xml(assembly, description), "new"
    if tokens[0] is not None:
        with open(xml_path, "rb") as fh:
            state = "same" if _is(fh.read(), assembly) else "different"
    plan = SourcesPlan(modelica, xml_path, xml, state, cmake_path, add_to_cmake(_read(cmake_path), assembly.name),
                       check_models(modelica, assembly, inspector))
    for fix in (i.fix for i in plan.issues if i.fix):
        try:
            content = plan.contents.setdefault(fix.path, _read(fix.path))
            plan.fixes[fix.id] = (fix, fix.apply(content))
        except SourcesError:
            continue  # left to the user
    plan.token = " ".join([f"{tokens[0]} {tokens[1]}", *(f"{file_token(p)}" for p in sorted(plan.contents))])
    return plan


def _replace(path: str, content: bytes) -> None:
    temporary = None
    try:
        mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o664
        handle, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".", suffix=".tmp")
        with os.fdopen(handle, "wb") as fh:
            fh.write(content)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except OSError as exc:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
        raise SourcesError(f"{path} cannot be written: {exc.strerror or exc}") from exc


def apply_plan(plan: SourcesPlan, token: str, replace: bool, fixes: list[str] = ()) -> list[str]:
    """Write what a plan shown to the user changes, with the fixes chosen; returns the files written."""
    if plan.token != token:
        raise SourcesConflict("The sources changed since they were read: check the changes again")
    if plan.xml_state == "different" and not replace:
        raise SourcesConflict(f"{os.path.basename(plan.xml_path)} is already in the sources")
    changed: dict[str, str] = {}
    for id_, (fix, _) in plan.fixes.items():
        if id_ in fixes:
            changed[fix.path] = fix.apply(changed.get(fix.path, plan.contents[fix.path])).content
    files = {} if plan.xml_state == "same" else {plan.xml_path: plan.xml}
    if plan.cmake.line is not None:
        files[plan.cmake_path] = plan.cmake.content.encode("utf-8")
    files.update((path, content.encode("utf-8")) for path, content in changed.items())
    for path, content in files.items():
        _replace(path, content)
    return list(files)
