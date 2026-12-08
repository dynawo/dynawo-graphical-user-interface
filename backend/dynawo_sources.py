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
CMakeLists of the preassembled models; its own models are copied there, and
the lines the models it uses need are proposed."""

import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date

from lxml import etree

from backend.extvar_file import read_extvar
from backend.model_assembly import Assembly, Unit, is_identifier, read_assemblies, to_xml
from backend.model_files import file_token, read_mandatory
from backend.modelica_inspector import InspectorError, ModelicaInspector
from backend.sources_models import Copy, dynawo_packages, is_inside, library_copies, own_model, plan_copies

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
    needs: str | None = None  # the copy that writes the file named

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


def check_model(modelica: str, name: str, file: str | None, added: dict[str, str] | None = None) -> list[SourceIssue]:
    """What a model needs to be built with the sources; `file`: the .mo read by the page,
    `added`: the copies that write files there, by file."""
    added = added or {}
    if name.startswith("Modelica."):
        return []  # comes with OpenModelica
    if not name.startswith("Dynawo."):
        return [SourceIssue(f"{name} is not in the Dynawo library: it has to be added to a package of it, and the "
                            "assembly to use its name there")]
    *packages, short = name.split(".")
    folder = os.path.join(modelica, *packages)
    relative = os.path.join(*packages)
    mo = os.path.join(folder, f"{short}.mo")
    if not os.path.isfile(mo) and mo not in added:
        return [SourceIssue(f"{relative}/{short}.mo is not in the sources")]
    issues = []
    cmake, order = os.path.join(folder, "CMakeLists.txt"), os.path.join(folder, "package.order")
    listed = _words(cmake)
    for extension in _EXTENSIONS:
        own, used = os.path.join(folder, short + extension), file and os.path.splitext(file)[0] + extension
        if own in added:
            if short + extension not in listed:
                issues.append(SourceIssue(f"{short}{extension} is not in {relative}/CMakeLists.txt",
                                          Fix(cmake, short + extension, added[own])))
        elif os.path.isfile(own):
            if short + extension not in listed:
                issues.append(SourceIssue(f"{short}{extension} is not in {relative}/CMakeLists.txt",
                                          Fix(cmake, short + extension)))
            if used and os.path.isfile(used) and not _same(own, used):
                issues.append(SourceIssue(f"{relative}/{short}{extension} is not the one read on this page"))
        elif used and os.path.isfile(used):
            issues.append(SourceIssue(f"{relative}/{short}{extension} is not in the sources"))
    if short not in _words(order):
        issues.append(SourceIssue(f"{short} is not in {relative}/package.order", Fix(order, short, added.get(mo))))
    while len(packages) > 1:
        child = packages.pop()
        parent = os.path.join(*packages)
        if child not in _words(os.path.join(modelica, parent, "CMakeLists.txt")):
            issues.append(SourceIssue(f"The folder {child} is not in {parent}/CMakeLists.txt"))
    return issues


def used_models(assembly: Assembly, inspector: ModelicaInspector) -> dict[str, tuple[str, ...]]:
    """The models of an assembly, and those they extend in a file of their own: their bases, by name."""
    classes = inspector.classes()
    names: dict[str, tuple[str, ...]] = {}
    for name in (n for u in assembly.units for n in (u.model, u.init) if n):
        try:
            bases = inspector.model(name).bases
        except InspectorError:
            names.setdefault(name, ())
            continue
        names[name] = bases
        for base in bases:
            if base in classes and base not in names and \
                    os.path.basename(classes[base].file) == f"{base.rpartition('.')[2]}.mo":
                try:
                    names[base] = inspector.model(base).bases
                except InspectorError:
                    names[base] = ()
    return names


def renamed_assembly(assembly: Assembly, renames: dict[str, str]) -> Assembly:
    """An assembly using the names its models have in the sources."""
    if not renames:
        return assembly
    units = [Unit(u.id, renames.get(u.model, u.model), renames.get(u.init, u.init) if u.init else None)
             for u in assembly.units]
    return Assembly(assembly.name, units, assembly.connects, assembly.init_connects)


def host_path(path: str) -> str:
    """A path as the host sees it, for a path of the work folder shared with Docker (GUI_WORK_DIR, mounted from
    HOST_WORK_DIR); any other path unchanged."""
    inside, outside = os.environ.get("GUI_WORK_DIR"), os.environ.get("HOST_WORK_DIR")
    if not inside or not outside or os.path.commonpath([path, inside]) != inside:
        return path
    relative = os.path.relpath(path, inside)
    if relative == ".":
        return outside
    separator = "\\" if "\\" in outside or re.match(r"[A-Za-z]:", outside) else "/"
    return outside.rstrip("\\/") + separator + relative.replace(os.sep, separator)


def repository_of(modelica: str) -> str | None:
    """Top of the git clone the sources are in."""
    folder = modelica
    while not os.path.exists(os.path.join(folder, ".git")):
        if os.path.dirname(folder) == folder:
            return None
        folder = os.path.dirname(folder)
    return folder


# ── Plan ─────────────────────────────────────────────────────────────────────

@dataclass
class SourcesPlan:
    modelica: str
    assembly: Assembly  # with the names of its models in the sources
    xml_path: str
    xml: bytes
    xml_state: str  # new, same or different
    cmake_path: str
    cmake: Change
    issues: list[SourceIssue] = field(default_factory=list)
    copies: list[Copy] = field(default_factory=list)  # of own models, those already there left out
    packages: list[str] = field(default_factory=list)  # to put own models in, when one is to choose
    fixes: dict[str, tuple[Fix, Change]] = field(default_factory=dict)  # those that can be made, by id
    contents: dict[str, str] = field(default_factory=dict)  # of the files of the fixes
    token: str = ""  # of what the files held

    def to_dict(self) -> dict:
        def fix(issue: SourceIssue) -> dict | None:
            made = self.fixes.get(issue.fix.id) if issue.fix else None
            return {"id": made[0].id, "path": made[0].path, "lines": made[1].context(),
                    "needs": made[0].needs} if made else None
        repository = repository_of(self.modelica)
        return {"modelica": self.modelica, "version": sources_version(self.modelica), "xml_path": self.xml_path,
                "xml": self.xml.decode("utf-8"), "xml_state": self.xml_state, "cmake_path": self.cmake_path,
                "cmake": self.cmake.context(), "token": self.token,
                "issues": [{"message": i.message, "fix": fix(i)} for i in self.issues],
                "copies": [c.to_dict() for c in self.copies], "packages": self.packages,
                "repository": repository, "repository_host": host_path(repository) if repository else None}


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


def make_plan(path: str, assembly: Assembly, description: str, inspector: ModelicaInspector,
              packages: dict[str, str] | None = None, written: dict[str, str] | None = None) -> SourcesPlan:
    """What adding an assembly to the sources changes; `packages`: those chosen for own models,
    `written`: digests of the files written on the page, by path."""
    if not is_identifier(assembly.name):
        raise SourcesError(f"'{assembly.name}' is not a valid name")
    modelica = find_sources(path)
    classes = inspector.classes()
    names = used_models(assembly, inspector)
    own = {n: (classes[n].file, bases) for n, bases in names.items() if n in classes
           and os.path.isfile(classes[n].file) and own_model(classes[n].file, modelica, inspector.toolchain.library_dir)}
    copies, renames, problems = plan_copies(modelica, own, packages or {})
    # Library models read elsewhere than in the sources.
    library = library_copies(modelica, {n: classes[n].file for n in names if n in classes and n not in own
                                        and not is_inside(classes[n].file, modelica)}, written or {})
    assembly = renamed_assembly(assembly, renames)
    added = {f.target: c.id for c in copies + library for f in c.files if f.state != "same"}
    issues = [SourceIssue(p) for p in problems]
    for copy in copies:
        if copy.name:
            # Its files are compared by the copy.
            issues += check_model(modelica, copy.name, None, added)
    copied = {c.model for c in library}
    for name in names:
        if name in copied:
            issues += check_model(modelica, name, None, added)
        elif name not in own:
            issues += check_model(modelica, name, classes[name].file if name in classes else None)

    xml_path = os.path.join(modelica, _FOLDER, f"{assembly.name}.xml")
    cmake_path = os.path.join(modelica, _FOLDER, "CMakeLists.txt")
    tokens = (file_token(xml_path), file_token(cmake_path))
    xml, state = source_xml(assembly, description), "new"
    if tokens[0] is not None:
        with open(xml_path, "rb") as fh:
            state = "same" if _is(fh.read(), assembly) else "different"
    plan = SourcesPlan(modelica, assembly, xml_path, xml, state, cmake_path,
                       add_to_cmake(_read(cmake_path), assembly.name), list(dict.fromkeys(issues)),
                       [c for c in copies if c.state != "same"] + library,
                       dynawo_packages(modelica) if any(not c.model.startswith("Dynawo.") for c in copies) else [])
    for fix in (i.fix for i in plan.issues if i.fix):
        try:
            content = plan.contents.setdefault(fix.path, _read(fix.path))
            plan.fixes[fix.id] = (fix, fix.apply(content))
        except SourcesError:
            continue  # left to the user
    copied = sorted(f.target for c in plan.copies for f in c.files)
    plan.token = " ".join([f"{tokens[0]} {tokens[1]}", *(f"{file_token(p)}" for p in [*sorted(plan.contents), *copied])])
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


def planned_files(plan: SourcesPlan, fixes: list[str] = (), copies: list[str] = ()) -> dict[str, bytes]:
    """Files a plan writes with the fixes and copies chosen, but the XML and its CMakeLists line."""
    files = {f.target: f.content for c in plan.copies if c.id in copies for f in c.files if f.state != "same"}
    changed: dict[str, str] = {}
    for id_, (fix, _) in plan.fixes.items():
        if id_ in fixes and (fix.needs is None or fix.needs in copies):
            changed[fix.path] = fix.apply(changed.get(fix.path, plan.contents[fix.path])).content
    files.update((path, content.encode("utf-8")) for path, content in changed.items())
    return files


def apply_plan(plan: SourcesPlan, token: str, replace: bool, fixes: list[str] = (),
               copies: list[str] = ()) -> list[str]:
    """Write what a plan shown to the user changes, with the fixes and copies chosen; returns the files written."""
    if plan.token != token:
        raise SourcesConflict("The sources changed since they were read: check the changes again")
    if plan.xml_state == "different" and not replace:
        raise SourcesConflict(f"{os.path.basename(plan.xml_path)} is already in the sources")
    if any(c.name is None for c in plan.copies if c.id in copies):
        raise SourcesError("Choose the package of each model copied")
    files = {} if plan.xml_state == "same" else {plan.xml_path: plan.xml}
    if plan.cmake.line is not None:
        files[plan.cmake_path] = plan.cmake.content.encode("utf-8")
    files.update(planned_files(plan, fixes, copies))
    for path, content in files.items():
        _replace(path, content)
    return list(files)
