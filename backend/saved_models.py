#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Assemblies saved by the user, kept out of any Dynawo so that they can be opened and compiled again."""

import filecmp
import hashlib
import json
import os
import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone

from backend.model_assembly import is_identifier

SAVED_DIR = os.path.join(os.path.expanduser("~"), ".config", "dynawo_ihm", "assembled_models")

# Version of the stored format, for reading older files later.
FORMAT = 1

_LOCK = threading.Lock()


class SavedModelError(Exception):
    """A model cannot be saved."""


def model_folder(name: str) -> str:
    if not is_identifier(name):
        raise SavedModelError(f"'{name}' is not a valid name")
    return os.path.join(SAVED_DIR, name)


def is_saved(name: str) -> bool:
    return is_identifier(name) and os.path.isfile(os.path.join(SAVED_DIR, name, "model.json"))


def read_model(name: str) -> dict | None:
    """What is saved of a model: format, saved, draft, folder, compiled; None without it."""
    try:
        with open(os.path.join(model_folder(name), "model.json"), encoding="utf-8") as fh:
            content = json.load(fh)
    except (OSError, ValueError, SavedModelError):
        return None
    return content if isinstance(content, dict) else None


def read_xml(name: str) -> bytes:
    try:
        with open(os.path.join(model_folder(name), f"{name}.xml"), "rb") as fh:
            return fh.read()
    except OSError as exc:
        raise SavedModelError(f"'{name}' cannot be read: {exc.strerror or exc}") from exc


def sources_folder(name: str) -> str | None:
    """The sources kept of a saved model, None without any."""
    path = os.path.join(model_folder(name), "sources")
    return path if os.path.isdir(path) else None


def _write(path: str, content: bytes) -> None:
    with open(f"{path}.tmp", "wb") as fh:
        fh.write(content)
    os.replace(f"{path}.tmp", path)


def _digest(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _copy_changed(library: str, reference: str, target: str) -> None:
    """Copy the files of a library that are not the same in the reference one."""
    for folder, _, files in os.walk(library):
        relative = os.path.relpath(folder, library)
        for file in files:
            source, other = os.path.join(folder, file), os.path.join(reference, relative, file)
            if not (os.path.isfile(other) and filecmp.cmp(source, other, shallow=False)):
                os.makedirs(os.path.join(target, relative), exist_ok=True)
                shutil.copyfile(source, os.path.join(target, relative, file))


def _replace_sources(folder: str, models: str | None, library: str | None, reference: str) -> None:
    temporary = os.path.join(folder, "sources.tmp")
    shutil.rmtree(temporary, ignore_errors=True)
    os.makedirs(temporary)
    if models:
        shutil.copytree(models, temporary, dirs_exist_ok=True)
    if library:
        _copy_changed(library, reference, temporary)
    shutil.rmtree(os.path.join(folder, "sources"), ignore_errors=True)
    if os.listdir(temporary):
        os.rename(temporary, os.path.join(folder, "sources"))
    else:
        os.rmdir(temporary)


def save_model(name: str, xml: bytes, draft: dict, folder: str, default_folder: bool = False) -> None:
    """Save an assembly. `folder`: the Modelica folder it was made with,
    `default_folder` when it is the one of the Dynawo. What was compiled of a model of that name is kept only
    when it is the one the draft comes from."""
    target = model_folder(name)
    with _LOCK:
        try:
            previous = read_model(name) if draft.get("saved") == name else None
            if previous is None and os.path.isdir(target):
                shutil.rmtree(target)
            os.makedirs(target, exist_ok=True)
            _write(os.path.join(target, f"{name}.xml"), xml)
            content = {"format": FORMAT, "saved": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "folder": folder, "default_folder": default_folder, "draft": {**draft, "saved": name},
                       "compiled": (previous or {}).get("compiled", [])}
            _write(os.path.join(target, "model.json"), json.dumps(content, indent=2).encode())
        except OSError as exc:
            raise SavedModelError(f"The model cannot be saved in {target}: {exc.strerror or exc}") from exc


def add_compiled(name: str, dynawo: str, library: str, models: str | None, replaced_library: str | None,
                 reference: str) -> None:
    """Record that a saved model was compiled with a Dynawo into `library`, and
    keep the sources it was compiled from: `models`, and what differs in
    `replaced_library` from `reference`, the library of the Dynawo."""
    target = model_folder(name)
    with _LOCK:
        content = read_model(name)
        if content is None:
            raise SavedModelError(f"'{name}' is no longer saved")
        try:
            _replace_sources(target, models, replaced_library, reference)
            entry = {"dynawo": dynawo, "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "xml": _digest(os.path.join(target, f"{name}.xml")), "library": _digest(library)}
            content["compiled"] = [c for c in content.get("compiled", []) if c.get("dynawo") != dynawo] + [entry]
            _write(os.path.join(target, "model.json"), json.dumps(content, indent=2).encode())
        except OSError as exc:
            raise SavedModelError(f"The model cannot be saved in {target}: {exc.strerror or exc}") from exc


def delete_model(name: str) -> None:
    folder = model_folder(name)
    with _LOCK:
        try:
            shutil.rmtree(folder)
        except FileNotFoundError:
            raise SavedModelError(f"'{name}' is not saved") from None
        except OSError as exc:
            raise SavedModelError(f"'{name}' cannot be deleted: {exc.strerror or exc}") from exc


# ── State ────────────────────────────────────────────────────────────────────

NEVER = "never"  # compiled with no Dynawo
NOT_HERE = "not_here"  # not in this Dynawo: compiled with others, or removed since
CHANGED = "changed"  # in this Dynawo, but changed since it was compiled
COMPILED = "compiled"


@dataclass
class SavedModel:
    name: str
    saved: str
    folder: str
    default_folder: bool
    models: list[str] = field(default_factory=list)
    state: str = NEVER
    changes: list[str] = field(default_factory=list)  # what changed since
    others: list[str] = field(default_factory=list)  # other Dynawo it was compiled with

    def to_dict(self) -> dict:
        return {"name": self.name, "saved": self.saved, "folder": self.folder, "default_folder": self.default_folder,
                "folder_exists": self.default_folder or os.path.isdir(self.folder), "models": self.models,
                "state": self.state, "changes": self.changes, "others": self.others}


def _origin(folder: str, sources: str) -> str:
    """Folder the sources kept were copied from."""
    if os.path.isdir(os.path.join(sources, "Dynawo")):  # another library, `folder` being in it or holding it
        while os.path.dirname(folder) != folder and not os.path.isfile(os.path.join(folder, "Dynawo", "package.mo")):
            folder = os.path.dirname(folder)
        return folder
    return os.path.dirname(folder) if os.path.isfile(os.path.join(folder, "package.mo")) else folder


def changed_sources(name: str, folder: str) -> list[str]:
    """Files of the user that are no longer as they were compiled; those that
    cannot be found any more are not told."""
    sources = sources_folder(name)
    if sources is None:
        return []
    origin, changed = _origin(os.path.abspath(folder), sources), []
    for parent, _, files in os.walk(sources):
        for file in files:
            kept = os.path.join(parent, file)
            relative = os.path.relpath(kept, sources)
            current = os.path.join(origin, relative)
            if os.path.isfile(current) and not filecmp.cmp(kept, current, shallow=False):
                changed.append(relative)
    return sorted(changed)


def list_models(dynawo: str | None, ddb: str | None) -> list[SavedModel]:
    """Saved models with their state for a Dynawo, the last saved first."""
    try:
        names = os.listdir(SAVED_DIR)
    except OSError:
        return []
    found = []
    for name in names:
        content = read_model(name) if is_saved(name) else None
        if content is None:
            continue
        folder = content.get("folder", "")
        draft = content.get("draft") or {}
        model = SavedModel(name, content.get("saved", ""), folder,
                           content.get("default_folder", os.path.basename(folder) == "ddb"),
                           [u.get("model", "") for u in draft.get("units", [])])
        compiled = content.get("compiled", [])
        model.others = [c["dynawo"] for c in compiled if c.get("dynawo") != dynawo]
        here = next((c for c in compiled if c.get("dynawo") == dynawo), None)
        library = os.path.join(ddb, f"{name}.so") if ddb else None
        if here and library and os.path.isfile(library) and _digest(library) == here.get("library"):
            if _digest(os.path.join(SAVED_DIR, name, f"{name}.xml")) != here.get("xml"):
                model.changes.append("the assembly")
            model.changes += changed_sources(name, folder)
            model.state = CHANGED if model.changes else COMPILED
        elif compiled:
            model.state = NOT_HERE
        found.append(model)
    return sorted(found, key=lambda m: m.saved, reverse=True)
