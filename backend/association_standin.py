#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

import copy
import xml.etree.ElementTree as ET

# Added models in a generated job: PowSyBl generates their reference model,
# then each is given the added library and its variables renamed by the
# model's mapping. Connectors and static references are shared by all models
# of a library: those of an added model get a renamed copy.
# Self-contained: the exported script runs these functions as they are.


def stand_in_dyd(dyd: bytes, by_id: dict[str, dict], by_static_id: dict[str, dict]) -> tuple[bytes, list[str]]:
    """The .dyd with the added models in place of their reference model.

    `by_id` (automation systems, by dynamic model id) and `by_static_id`
    (equipment) give {lib, reference, mapping: {variable: new name, None to
    drop a static reference}}. Returns the .dyd and the variables PowSyBl used
    that a mapping does not cover, as "lib: variable"."""
    ns = "{http://www.rte-france.com/dynawo}"
    ET.register_namespace("dyn", ns[1:-1])
    root = ET.fromstring(dyd)
    swaps = {}
    for bbm in root.findall(ns + "blackBoxModel"):
        entry = by_id.get(bbm.get("id")) or by_static_id.get(bbm.get("staticId"))
        if entry and bbm.get("lib") == entry["reference"]:
            swaps[bbm.get("id")] = entry
    missing: list[str] = []

    def renamed(model_id: str, var: str) -> str | None:
        mapping = swaps[model_id]["mapping"]
        if var in mapping:
            return mapping[var]
        if f"{swaps[model_id]['lib']}: {var}" not in missing:
            missing.append(f"{swaps[model_id]['lib']}: {var}")
        return var

    taken = {e.get("id") for e in root.iter() if e.get("id")}
    copies: dict[tuple, str] = {}

    def renamed_copy(element, entries: tuple, rename) -> str:
        """Id of a copy of a connector or static reference, renamed for these
        added models: their library in place of their reference in its id."""
        key = (element.tag, element.get("id"), tuple(e and e["lib"] for e in entries))
        if key not in copies:
            new = copy.deepcopy(element)
            base = element.get("id")
            for entry in filter(None, entries):
                base = base.replace(entry["reference"], entry["lib"]) if entry["reference"] in base \
                    else f"{base}-{entry['lib']}"
            new_id, n = base, 2
            while new_id in taken:
                new_id, n = f"{base}-{n}", n + 1
            taken.add(new_id)
            new.set("id", new_id)
            rename(new)
            root.insert(list(root).index(element) + 1, new)
            copies[key] = new_id
        return copies[key]

    references = {e.get("id"): e for e in root.findall(ns + "macroStaticReference")}
    for bbm in root.findall(ns + "blackBoxModel"):
        model_id = bbm.get("id")
        if model_id not in swaps:
            continue
        bbm.set("lib", swaps[model_id]["lib"])
        for ref in bbm.findall(ns + "staticRef"):
            var = renamed(model_id, ref.get("var"))
            if var is None:
                bbm.remove(ref)
            else:
                ref.set("var", var)
        for msr in bbm.findall(ns + "macroStaticRef"):
            reference = references.get(msr.get("id"))
            if reference is None:
                continue

            def rename_refs(new, model_id=model_id):
                for ref in new.findall(ns + "staticRef"):
                    var = renamed(model_id, ref.get("var"))
                    if var is None:
                        new.remove(ref)
                    else:
                        ref.set("var", var)
            msr.set("id", renamed_copy(reference, (swaps[model_id],), rename_refs))

    connectors = {e.get("id"): e for e in root.findall(ns + "macroConnector")}
    for mc in root.findall(ns + "macroConnect"):
        sides = [i for i in (1, 2) if mc.get(f"id{i}") in swaps]
        connector = connectors.get(mc.get("connector"))
        if not sides or connector is None:
            continue

        def rename_connects(new, mc=mc, sides=sides):
            for c in new.findall(ns + "connect"):
                for i in sides:
                    c.set(f"var{i}", renamed(mc.get(f"id{i}"), c.get(f"var{i}")))
        entries = tuple(swaps[mc.get(f"id{i}")] if i in sides else None for i in (1, 2))
        mc.set("connector", renamed_copy(connector, entries, rename_connects))
    for c in root.findall(ns + "connect"):
        for i in (1, 2):
            if c.get(f"id{i}") in swaps:
                c.set(f"var{i}", renamed(c.get(f"id{i}"), c.get(f"var{i}")))
    return ET.tostring(root, xml_declaration=True, encoding="UTF-8"), missing


def stand_in_values(par: bytes, set_id: str, entry: dict) -> dict[str, str]:
    """Values PowSyBl reads for the reference model of an added one, from the
    library parameters they are mapped to in the set; 1 for the others (PowSyBl
    only needs them to write the job)."""
    ns = "{http://www.rte-france.com/dynawo}"
    values = {p.get("name"): p.get("value") for s in ET.fromstring(par).findall(ns + "set") if s.get("id") == set_id
              for p in s.findall(ns + "par") if p.get("value")}
    return {name: values.get(entry["parameters"].get(name) or "", "1") for name in entry["parameters"]}
