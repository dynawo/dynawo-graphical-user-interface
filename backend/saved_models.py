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


def save_model(name: str, xml: bytes, draft: dict, folder: str) -> None:
    """Save an assembly. What was compiled of a model of that name is kept only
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
                       "folder": folder, "draft": {**draft, "saved": name},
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
