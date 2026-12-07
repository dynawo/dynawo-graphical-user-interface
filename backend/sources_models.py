#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Models of an assembly copied into Dynawo sources: own models, where they
go and their files there; files of library models changed on the page or
differing from the sources."""

import difflib
import hashlib
import os
import re
from dataclasses import dataclass
from datetime import date

_EXTENSIONS = (".mo", ".extvar", ".mandatoryParam")

_LICENCE = """Copyright (c) {year}, RTE (http://www.rte-france.com)
See AUTHORS.txt
All rights reserved.
This Source Code Form is subject to the terms of the Mozilla Public
License, v. 2.0. If a copy of the MPL was not distributed with this
file, you can obtain one at http://mozilla.org/MPL/2.0/.
SPDX-License-Identifier: MPL-2.0

This file is part of Dynawo, a hybrid C++/Modelica open source suite
of simulation tools for power systems."""

_WITHIN = re.compile(r"^\s*within\b[^;]*;[ \t]*\n?", re.MULTILINE)


@dataclass(frozen=True)
class CopiedFile:
    source: str
    target: str
    content: bytes
    state: str  # new, same or different

    def diff(self) -> str:
        """Changes made to the file of the sources, when there is one."""
        if self.state != "different":
            return ""
        with open(self.target, encoding="utf-8", errors="replace") as fh:
            before = fh.read().splitlines(keepends=True)
        after = self.content.decode("utf-8", errors="replace").splitlines(keepends=True)
        return "".join(difflib.unified_diff(before, after, "in the sources", "copied"))


@dataclass(frozen=True)
class Copy:
    """Files of a model copied into the sources."""
    model: str  # its name on the page
    name: str | None  # its name in the sources; None until its package is chosen
    files: tuple[CopiedFile, ...] = ()
    # own: a model of yours; page: a file written on the page; missing: not in the sources;
    # differs: another version, or changed by hand.
    reason: str = "own"
    part: str = ""  # the extension, for one file of a library model

    @property
    def id(self) -> str:
        return f"copy:{self.model}{self.part}"

    @property
    def proposed(self) -> bool:
        """Whether it is made unless refused."""
        if self.reason == "own":
            return self.state != "different"
        return self.reason == "page" or (self.reason == "missing" and self.part != ".mo")

    @property
    def state(self) -> str:
        states = {f.state for f in self.files}
        return "different" if "different" in states else "same" if states == {"same"} else "new"

    def to_dict(self) -> dict:
        return {"id": self.id, "model": self.model, "name": self.name,
                "package": self.name.rpartition(".")[0] if self.name else None, "state": self.state,
                "reason": self.reason, "proposed": self.proposed,
                "files": [{"source": f.source, "target": f.target, "state": f.state, "diff": f.diff(),
                           "content": f.content.decode("utf-8", errors="replace")} for f in self.files]}


# ── Packages ─────────────────────────────────────────────────────────────────

def dynawo_packages(modelica: str) -> list[str]:
    """Packages of the Dynawo library of the sources, each in its own folder."""
    found = []
    for folder, folders, _ in os.walk(os.path.join(modelica, "Dynawo")):
        folders[:] = sorted(f for f in folders if not f.startswith("."))
        if os.path.isfile(os.path.join(folder, "package.mo")):
            found.append(os.path.relpath(folder, modelica).replace(os.sep, "."))
    return found


def default_package(bases: tuple[str, ...], packages: set[str]) -> str | None:
    """The package of the closest Dynawo model a model extends."""
    for base in bases:
        package = base.rpartition(".")[0]
        if base.startswith("Dynawo.") and package in packages:
            return package
    return None


# ── Contents ─────────────────────────────────────────────────────────────────

def _licence(prefix: str, year: int) -> str:
    return "\n".join(f"{prefix}{line}".rstrip() for line in _LICENCE.format(year=year).splitlines())


def _renamed(text: str, renames: dict[str, str], own: str) -> str:
    """References to other models renamed, with their full name."""
    for old, new in renames.items():
        if old != own:
            text = re.sub(rf"(?<![\w.]){re.escape(old)}(?!\w)", new, text)
    return text


def model_text(text: str, package: str, renames: dict[str, str], own: str, year: int) -> str:
    """A .mo moved into a package of the sources, with the licence."""
    text = _renamed(_WITHIN.sub("", text, count=1) if _starts_with_within(text) else text, renames, own)
    head = f"within {package};\n\n"
    if "Copyright" not in text:
        head += f"/*\n{_licence('* ', year)}\n*/\n\n"
    return head + text.lstrip("\n")


def _starts_with_within(text: str) -> bool:
    """Whether a `within` comes before the first class."""
    found = _WITHIN.search(text)
    return found is not None and not re.search(r"\b(model|block|class|package|connector|record|function)\b",
                                               _no_comments(text[:found.start()]))


def _no_comments(text: str) -> str:
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.DOTALL)


def xml_text(text: str, year: int) -> str:
    """An .extvar or .mandatoryParam with the licence."""
    if "Copyright" in text:
        return text
    comment = f"<!--\n{_licence('    ', year)}\n-->\n"
    declaration = re.match(r"\s*<\?xml[^>]*\?>[ \t]*\n?", text)
    if declaration:
        return text[:declaration.end()].rstrip() + "\n" + comment + text[declaration.end():].lstrip("\n")
    return comment + text.lstrip("\n")


def _same(target: str, content: bytes) -> bool:
    with open(target, "rb") as fh:
        return fh.read().splitlines() == content.splitlines()


# ── Copies ───────────────────────────────────────────────────────────────────

def is_inside(file: str, folder: str) -> bool:
    folder = os.path.realpath(folder)
    return os.path.commonpath([os.path.realpath(file), folder]) == folder


def own_model(file: str, modelica: str, library_dir: str) -> bool:
    """Whether a file is neither in the sources nor in the library of the selected Dynawo."""
    return not is_inside(file, modelica) and not is_inside(file, library_dir)


def plan_copies(modelica: str, models: dict[str, tuple[str, tuple[str, ...]]], packages: dict[str, str],
                year: int | None = None) -> tuple[list[Copy], dict[str, str], list[str]]:
    """Copies of own models: (copies, new names by name on the page, what cannot be copied).
    `models`: (file, bases) by name; `packages`: those chosen, by name on the page."""
    year = year or date.today().year
    known = set(dynawo_packages(modelica))
    copies, renames, problems, chosen = [], {}, [], {}
    for name, (file, bases) in models.items():
        short = name.rpartition(".")[2]
        if os.path.basename(file) != f"{short}.mo":
            problems.append(f"{name} is not alone in its file {os.path.basename(file)}: copy it into the sources "
                            "yourself")
            continue
        if name.startswith("Dynawo."):
            chosen[name] = name.rpartition(".")[0]
            if chosen[name] not in known:
                problems.append(f"The package {chosen[name]} of {name} is not in the sources: add it yourself")
                del chosen[name]
            continue
        package = packages.get(name) or default_package(bases, known)
        if package and package not in known:
            package = None
        chosen[name] = package
        if package:
            renames[name] = f"{package}.{short}"
    for name, package in chosen.items():
        if package is None:
            copies.append(Copy(name, None))
            continue
        short, source = name.rpartition(".")[2], os.path.splitext(models[name][0])[0]
        folder = os.path.join(modelica, *package.split("."))
        files = []
        for extension in _EXTENSIONS:
            if not os.path.isfile(source + extension):
                continue
            with open(source + extension, encoding="utf-8", errors="replace", newline="") as fh:
                text = fh.read()
            if name in renames:
                text = model_text(text, package, renames, name, year) if extension == ".mo" else xml_text(text, year)
            content = text.encode("utf-8")
            target = os.path.join(folder, short + extension)
            state = "new" if not os.path.exists(target) else "same" if _same(target, content) else "different"
            files.append(CopiedFile(source + extension, target, content, state))
        copies.append(Copy(name, renames.get(name, name), tuple(files)))
    return copies, renames, problems


def library_copies(modelica: str, models: dict[str, str], written: dict[str, str]) -> list[Copy]:
    """Files of library models that are not those of the sources. `models`: their .mo, by name;
    `written`: digests of the files written on the page, by path."""
    copies = []
    for name, file in models.items():
        if not name.startswith("Dynawo."):
            continue
        short, source = name.rpartition(".")[2], os.path.splitext(file)[0]
        if os.path.basename(file) != f"{short}.mo":
            continue
        folder = os.path.join(modelica, *name.split(".")[:-1])
        for extension in _EXTENSIONS:
            path, target = source + extension, os.path.join(folder, short + extension)
            if not os.path.isfile(path):
                continue
            with open(path, "rb") as fh:
                content = fh.read()
            if os.path.exists(target) and _same(target, content):
                continue
            state = "different" if os.path.exists(target) else "new"
            page = written.get(os.path.realpath(path)) == hashlib.sha256(content).hexdigest()
            reason = "page" if page else "missing" if state == "new" else "differs"
            copies.append(Copy(name, name, (CopiedFile(path, target, content, state),), reason, extension))
    return copies
