#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Built-in versions and in-place replacement of the Dynawo and DynaFlow
Launcher versions the app manages."""

import os
import shutil

# Folders of the releases baked into the Docker image, by kind of release.
# Unset outside Docker: nothing is built-in there.
_PREINSTALLED_VARS = {
    "dynawo": "DYNAWO_PREINSTALLED_DIR",
    "dynaflow": "DYNAFLOW_PREINSTALLED_DIR",
}

# The image only bakes Linux releases.
_BUILTIN_OS = "Linux"


def _check_name(name: str) -> None:
    """Refuse a version or OS name that would leave its folder."""
    if not name or name.startswith(".") or "/" in name or os.sep in name:
        raise ValueError(f"Invalid name: {name!r}")


def is_builtin(kind: str, os_key: str, version: str) -> bool:
    """True when the Docker image ships this version, even if it was updated since."""
    _check_name(os_key)
    _check_name(version)
    base = os.environ.get(_PREINSTALLED_VARS[kind], "")
    return bool(base) and os_key == _BUILTIN_OS and os.path.isdir(os.path.join(base, version))


def _sibling(version_dir: str, suffix: str) -> str:
    """Hidden folder next to version_dir, on the same filesystem."""
    parent, name = os.path.split(os.path.normpath(version_dir))
    return os.path.join(parent, f".{name}.{suffix}")


def _remove(path: str) -> None:
    """Delete a link, folder or file. A link is removed, never followed."""
    if os.path.islink(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.remove(path)


def staging_dir(version_dir: str) -> str:
    """Empty folder path to download a new copy of version_dir into."""
    staged = _sibling(version_dir, "update")
    _remove(staged)
    return staged


def swap_in(staged: str, target: str) -> None:
    """Replace target (folder or link) by the staged folder.

    The old target is set aside first and put back if the swap fails."""
    if not os.path.isdir(staged) or not os.listdir(staged):
        raise FileNotFoundError(f"Nothing downloaded in {staged}")
    old = _sibling(target, "old")
    _remove(old)
    had_target = os.path.lexists(target)
    if had_target:
        os.rename(target, old)
    try:
        os.rename(staged, target)
    except OSError:
        if had_target:
            os.rename(old, target)
        raise
    _remove(old)
