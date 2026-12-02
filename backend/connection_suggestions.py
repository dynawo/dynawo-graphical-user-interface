#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Which connectors of several models can be joined, and which are worth proposing."""

import difflib
import re
from dataclasses import dataclass, field

from backend.modelica_inspector import Connector, ModelInfo

# Why a candidate is offered, the strongest first.
SAME_NAME = "same_name"  # whatever the case
SAME_QUANTITY = "same_quantity"
SIMILAR = "similar"  # close name or description
SAME_TYPE = "same_type"
SHARED_SIGNAL = "shared_signal"  # two inputs, or two connectors without direction

# Name and description likeness (0 to 2) from which a candidate is "similar".
_SIMILAR = 1.2

# Words of a description that do not tell what the variable is.
_COMMON_WORDS = {"in", "pu", "base", "of", "at", "the", "a", "an", "and", "or", "for", "from", "to", "is", "if",
                 "by", "start", "initial", "value"}


@dataclass(frozen=True)
class Candidate:
    unit: str
    variable: str
    reason: str
    score: float

    def to_dict(self) -> dict:
        return {"unit": self.unit, "variable": self.variable, "reason": self.reason, "score": round(self.score, 3)}


@dataclass
class Suggestion:
    """What an input (or a connector without direction) of a unit can be joined to."""
    unit: str
    connector: Connector
    candidates: list[Candidate] = field(default_factory=list)
    proposed: Candidate | None = None

    def to_dict(self) -> dict:
        return {"unit": self.unit, "connector": self.connector.to_dict(),
                "candidates": [c.to_dict() for c in self.candidates],
                "proposed": self.proposed.to_dict() if self.proposed else None}


def compatible(a: Connector, b: Connector) -> bool:
    """Whether Modelica can join them: same type and dimensions."""
    return a.type == b.type and a.dims == b.dims


def _words(description: str) -> set[str]:
    text = re.sub(r"\(.*?\)", " ", description.lower())  # units and bases
    return set(re.findall(r"[a-z0-9]+", text)) - _COMMON_WORDS


def _likeness(a: Connector, b: Connector) -> float:
    """Likeness of two names plus likeness of their descriptions, 0 to 2."""
    names = difflib.SequenceMatcher(None, a.name.lower(), b.name.lower()).ratio()
    words_a, words_b = _words(a.description), _words(b.description)
    union = words_a | words_b
    return names + (len(words_a & words_b) / len(union) if union else 0.0)


def _candidate(target: Connector, unit: str, source: Connector) -> Candidate | None:
    if not compatible(target, source):
        return None
    likeness = _likeness(target, source)
    same_name = source.name.lower() == target.name.lower()
    if target.direction == "input" and source.direction == "output":
        same_quantity = target.quantity is not None and target.quantity == source.quantity
        score = likeness + (0.5 if same_quantity else 0.0)
        if same_name:
            return Candidate(unit, source.name, SAME_NAME, 3 + score)
        if likeness >= _SIMILAR:
            return Candidate(unit, source.name, SIMILAR, score)
        return Candidate(unit, source.name, SAME_QUANTITY if same_quantity else SAME_TYPE, score)
    if target.direction == source.direction:
        return Candidate(unit, source.name, SHARED_SIGNAL, 1 if same_name else likeness - 3)
    return None


def suggest(units: dict[str, ModelInfo], expected: dict[str, set[str]] | None = None) -> list[Suggestion]:
    """Suggestions for every input and connector without direction of the units.

    `expected`: per unit, the inputs that must be given a value (None: all).
    The others are proposed a connection only when the names are the same.
    """
    suggestions = []
    for unit, model in units.items():
        for target in model.connectors:
            if target.direction == "output":
                continue
            found = [c for other, info in units.items() if other != unit
                     for source in info.connectors if (c := _candidate(target, other, source))]
            found.sort(key=lambda c: (-c.score, c.unit, c.variable))
            suggestion = Suggestion(unit, target, found)
            suggestion.proposed = _proposed(suggestion, None if expected is None else expected.get(unit, set()))
            suggestions.append(suggestion)
    return suggestions


def _proposed(suggestion: Suggestion, expected: set[str] | None) -> Candidate | None:
    best = next(iter(suggestion.candidates), None)
    if best is None:
        return None
    needed = expected is None or suggestion.connector.name in expected
    if best.reason == SAME_NAME or (needed and best.reason in (SIMILAR, SAME_QUANTITY)):
        return best
    return None
