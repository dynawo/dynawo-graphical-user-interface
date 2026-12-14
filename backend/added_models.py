#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""The compiled models the GUI added to the ddb of a Dynawo."""

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime, timezone

# In the ddb: lost with it when the Dynawo is installed again.
_LIST = "dynawo_gui_models.json"

_EXTENSIONS = (".so", ".extvar", ".desc.xml")  # the GUI sees a model once its .desc.xml is there
_LOCK = threading.Lock()


class AddModelError(Exception):
    """A model cannot be added."""


class ModelExists(AddModelError):
    """The ddb already has a model of that name."""


def _digest(path: str) -> str | None:
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def _read(ddb: str) -> dict[str, dict]:
    try:
        with open(os.path.join(ddb, _LIST), encoding="utf-8") as fh:
            content = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(content, dict):
        return {}
    return {name: entry for name, entry in content.items()
            if isinstance(entry, dict) and isinstance(entry.get("libraries"), list)}


def _write(ddb: str, models: dict[str, dict]) -> None:
    path = os.path.join(ddb, _LIST)
    with open(f"{path}.tmp", "w", encoding="utf-8") as fh:
        json.dump(models, fh, indent=2)
    os.replace(f"{path}.tmp", path)


def library_names(ddb: str) -> frozenset[str]:
    """Names taken by the files of a ddb."""
    try:
        files = os.listdir(ddb)
    except OSError:
        return frozenset()
    return frozenset(f[: -len(e)] for f in files for e in _EXTENSIONS if f.endswith(e) and not f.startswith("."))


def added_names(ddb: str) -> frozenset[str]:
    """Models of a ddb added by the GUI, whose library is still the one it added."""
    return frozenset(name for name, entry in _read(ddb).items()
                     if _digest(os.path.join(ddb, f"{name}.so")) in entry["libraries"])


def free_name(ddb: str, name: str) -> str:
    """A name no model of the ddb has: `name`, else name_2, name_3…"""
    taken = library_names(ddb)
    candidate, number = name, 1
    while candidate in taken:
        number += 1
        candidate = f"{name}_{number}"
    return candidate


def check_name(ddb: str, name: str, replace: bool) -> None:
    """Raise when a model of that name cannot be added."""
    if not os.access(ddb, os.W_OK):
        raise AddModelError(f"No model can be added to this Dynawo: {ddb} is read-only")
    if name not in library_names(ddb):
        return
    if name not in added_names(ddb):
        raise AddModelError(f"This Dynawo already has a model named '{name}', which was not added here: "
                            "choose another name")
    if not replace:
        raise ModelExists(f"'{name}' was already added to this Dynawo")


def add_model(ddb: str, name: str, folder: str, replace: bool) -> None:
    """Add the files of a compiled model, found in `folder`."""
    with _LOCK:
        check_name(ddb, name, replace)
        temporary: dict[str, str] = {}
        try:
            for extension in _EXTENSIONS:
                source = os.path.join(folder, name + extension)
                if os.path.isfile(source):
                    temporary[extension] = os.path.join(ddb, f".{name}{extension}.tmp")
                    shutil.copy(source, temporary[extension])
            models = _read(ddb)
            previous = models.get(name, {}).get("libraries", []) if replace else []
            digest = _digest(temporary[".so"])
            # Listed first, with both libraries: still known as added if this stops halfway.
            models[name] = {"libraries": [*previous, digest],
                            "added": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            _write(ddb, models)
            for extension in _EXTENSIONS:
                target = os.path.join(ddb, name + extension)
                if extension in temporary:
                    os.replace(temporary[extension], target)
                elif os.path.exists(target):
                    os.unlink(target)
            models[name]["libraries"] = [digest]
            _write(ddb, models)
        except OSError as exc:
            raise AddModelError(f"The model cannot be added to {ddb}: {exc.strerror or exc}") from exc
        finally:
            for path in temporary.values():
                if os.path.exists(path):
                    os.unlink(path)


def remove_model(ddb: str, name: str) -> None:
    """Remove a model added by the GUI."""
    with _LOCK:
        if name not in added_names(ddb):
            raise AddModelError(f"'{name}' was not added here")
        try:
            # The .desc.xml first: the GUI no longer sees the model.
            for extension in reversed(_EXTENSIONS):
                path = os.path.join(ddb, name + extension)
                if os.path.exists(path):
                    os.unlink(path)
            _write(ddb, {n: e for n, e in _read(ddb).items() if n != name})
        except OSError as exc:
            raise AddModelError(f"'{name}' cannot be removed from {ddb}: {exc.strerror or exc}") from exc
