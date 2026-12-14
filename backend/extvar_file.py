#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Reads the .extvar of a Modelica model: its variables whose equation is in another model."""

import os
from dataclasses import dataclass

from lxml import etree

_NS = "{http://www.rte-france.com/dynawo}"


@dataclass(frozen=True)
class ExternalVariable:
    id: str
    type: str
    optional: bool = False
    default: str | None = None
    size: int | None = None  # of an array

    def to_dict(self) -> dict:
        return {"id": self.id, "type": self.type, "optional": self.optional, "default": self.default,
                "size": self.size}


def extvar_path(mo_file: str) -> str:
    return os.path.splitext(mo_file)[0] + ".extvar"


def read_extvar(path: str) -> dict[str, ExternalVariable] | None:
    """External variables by id, None when the file is missing or unreadable."""
    try:
        root = etree.parse(path, etree.XMLParser(resolve_entities=False, no_network=True)).getroot()
    except (OSError, etree.XMLSyntaxError):
        return None
    try:
        return _variables(root)
    except ValueError:
        return None


def _variables(root) -> dict[str, ExternalVariable]:
    return {v.get("id"): ExternalVariable(v.get("id"), v.get("type", ""),
                                          v.get("optional", "false").lower() in ("true", "1"),
                                          v.get("defaultValue"), int(v.get("size")) if v.get("size") else None)
            for v in root.iter(f"{_NS}variable") if v.get("id")}
