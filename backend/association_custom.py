#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

import glob
import json
import os
import re
import threading
import xml.etree.ElementTree as ET

# Models added by the user: libraries of the selected Dynawo's ddb unknown to
# PowSyBl. PowSyBl generates a built-in model of the category in their place
# (the reference), then the generated .dyd is given the added library (see
# association_standin). A library declaring the reference's names keeps them;
# another one gets them renamed by a mapping the user checks.
# What PowSyBl uses of a model (connected variables, static references,
# values it reads) is learnt by generating it with the fake Dynawo; an
# automation system is generated on an element given the equipment model it
# connects to, whose own variables and values are left out.

_NS = "{http://www.rte-france.com/dynawo}"

# Categories whose interface cannot be probed on a single element: their
# models make PowSyBl require a model on every branch, or every bus.
UNSUPPORTED_CATEGORIES = {"Line", "Transformer", "Bus", "InfiniteBus"}

SHARED_PATH = os.path.join(os.path.expanduser("~"), ".config", "dynawo_ihm", "association_custom_models.json")

_PROBE_PREFIX = "__PROBE__"
_MISSING_PARAMETER = re.compile(r"Parameter (\S+) not found in set (\S+)")

_shared_lock = threading.Lock()


def numeric_version(version: str) -> str:
    """"1.7.1 (rev:v1.7-1250b93)" -> "1.7.1", the form of PowSyBl's version ranges."""
    match = re.match(r"\s*(\d+(?:\.\d+)*)", version)
    return match.group(1) if match else version.strip()


# ── Worker side ───────────────────────────────────────────────────────────────

def _probe_element(network, element_type: dict, category: str) -> str | None:
    """An element of the probe network to put a model of the category on."""
    from backend.association_rules import element_table

    if element_type["id"] == "HVDC_LINE":
        lines = network.get_hvdc_lines(all_attributes=True)
        vsc = set(network.get_vsc_converter_stations().index)
        wanted = [i for i, r in lines.iterrows() if (r["converter_station1_id"] in vsc) == (category == "HvdcVsc")]
        return wanted[0] if wanted else None
    ids = list(element_table(network, element_type)["id"])
    return ids[0] if ids else None


class _Prober:
    """Generates models of a category, one at a time, on an element of
    pypowsybl's four-substation network with the fake Dynawo of a worker, with
    an empty parameter set (set P, set E for the equipment of an automation
    system) filled with 1 for each value PowSyBl asks for."""

    def __init__(self, dynawo_version: str):
        import pypowsybl as pp

        from backend.powsybl_config import worker_fake_dynawo_dir, worker_tmp_dir

        self.tmp_dir, fake_dir = worker_tmp_dir(), worker_fake_dynawo_dir()
        if not self.tmp_dir or not fake_dir:
            raise RuntimeError("not running in a pypowsybl worker")
        with open(os.path.join(fake_dir, "version"), "w", encoding="utf-8") as fh:
            fh.write(dynawo_version + "\n")
        self.network = pp.network.create_four_substations_node_breaker_network()
        self.par_path = os.path.join(self.tmp_dir, "probe.par")

    def _run(self, mapping, values: dict[str, list[str]]) -> tuple[str | None, dict[str, bytes]]:
        """PowSyBl's error, and the .jobs, .dyd and .par it wrote."""
        import pypowsybl.dynamic as dyn
        import pypowsybl.report as rep

        from backend.association_generate import _cleanup_dynawo_run_dirs, _dynawo_run_dirs

        sets = "".join(f'<dyn:set id="{s}">'
                       + "".join(f'<dyn:par type="DOUBLE" name="{n}" value="1"/>' for n in values.get(s, []))
                       + "</dyn:set>" for s in ("P", "E"))
        with open(self.par_path, "w", encoding="utf-8") as fh:
            fh.write('<?xml version="1.0"?><dyn:parametersSet xmlns:dyn="http://www.rte-france.com/dynawo">'
                     f'{sets}<dyn:set id="N"/><dyn:set id="S"/></dyn:parametersSet>')
        before = _dynawo_run_dirs(self.tmp_dir)
        error = None
        try:
            dyn.Simulation().run(self.network, mapping, parameters=dyn.Parameters(0, 1, {
                "parametersFile": self.par_path, "network.parametersFile": self.par_path, "network.parametersId": "N",
                "solver.type": "IDA", "solver.parametersFile": self.par_path, "solver.parametersId": "S",
            }), report_node=rep.ReportNode())
        except Exception as exc:
            error = str(exc)
        new_dirs = _dynawo_run_dirs(self.tmp_dir) - before
        files = {}
        for run_dir in new_dirs:
            for path in glob.glob(os.path.join(run_dir, "*.jobs")) + glob.glob(os.path.join(run_dir, "*.dyd")) \
                    + glob.glob(os.path.join(run_dir, "*.par")):
                with open(path, "rb") as fh:
                    files[os.path.basename(path)] = fh.read()
        _cleanup_dynawo_run_dirs(self.tmp_dir, new_dirs)
        return error, files

    @staticmethod
    def _add(mapping, c: dict, element: str, model: str) -> str:
        """Add a model of the category on the element; returns its dynamic model id."""
        automation = c.get("automation")
        if automation is None:
            mapping.add_dynamic_model(category_name=c["category"], static_id=element,
                                      parameter_set_id="P", model_name=model)
            return element
        if automation["equipment"]:
            mapping.add_dynamic_model(category_name=automation["equipment"]["category"], static_id=element,
                                      parameter_set_id="E", model_name=automation["equipment"]["model"])
        dynamic_id = _PROBE_PREFIX + "AUTOMATION"
        mapping.add_dynamic_model(category_name=c["category"], dynamic_model_id=dynamic_id, parameter_set_id="P",
                                  model_name=model, **{f: element for f in automation["element_fields"]},
                                  **automation["fields"])
        return dynamic_id

    def generate(self, c: dict, values: dict[str, list[str]] | None = None) -> dict:
        """The first of the probe's models PowSyBl keeps (one out of its Dynawo
        version range is left out): {model, model_id, files, values} or {error}.
        `values`: parameters the sets hold from the start."""
        import pypowsybl.dynamic as dyn

        element = _probe_element(self.network, c["element_type"], c["category"])
        if not element:
            return {"error": "no element to probe"}
        for model in c["models"]:
            values = {k: list(v) for k, v in (values or {}).items()}
            for _ in range(10):
                mapping = dyn.ModelMapping()
                model_id = self._add(mapping, c, element, model)
                error, files = self._run(mapping, values)
                missing = _MISSING_PARAMETER.search(error or "")
                if not missing or missing.group(2) not in ("P", "E"):
                    break
                values.setdefault(missing.group(2), []).append(missing.group(1))
            if error:
                return {"error": error}
            dyd = files.get("powsybl_dynawo.dyd")
            if dyd is None:
                return {"error": "nothing written"}
            if any(m.get("id") == model_id for m in ET.fromstring(dyd).iter(_NS + "blackBoxModel")):
                return {"model": model, "model_id": model_id, "files": files, "values": values}
        return {"error": "PowSyBl left out the probed models"}


def probe_in_worker(dynawo_version: str, probes: list[dict]) -> list[dict]:
    """Worker entry point. For each {category, element_type, models}: what
    PowSyBl uses of the first of `models` it keeps (see _Prober). Automation
    systems also hold `automation`: {element_fields, fields (other field
    values), equipment: {category, model} or None}.

    Returns, per probe, {model, variables, connected, static, parameters} or
    {error}: `variables` are `connected` and `static` together."""
    try:
        prober = _Prober(dynawo_version)
    except RuntimeError as exc:
        return [{"error": str(exc)} for _ in probes]

    def probe(c: dict) -> dict:
        result = prober.generate(c)
        if "error" in result:
            return result
        connected, static = model_variables(result["files"]["powsybl_dynawo.dyd"], result["model_id"])
        return {"model": result["model"], "variables": sorted(connected | static), "connected": sorted(connected),
                "static": sorted(static), "parameters": result["values"].get("P", [])}

    return [probe(c) for c in probes]


def probe_job_in_worker(dynawo_version: str, probe: dict, values: dict[str, list[str]]) -> dict:
    """Worker entry point: the job PowSyBl writes for the probe (see _Prober),
    its sets holding `values` (with value 1), {model_id, files: {name: bytes}}
    or {error}."""
    try:
        result = _Prober(dynawo_version).generate(probe, values)
    except RuntimeError as exc:
        return {"error": str(exc)}
    return result if "error" in result else {"model_id": result["model_id"], "files": result["files"]}


def model_variables(dyd: bytes, model_id: str) -> tuple[set[str], set[str]]:
    """(connected, static) variables of a model in a .dyd: its side of each
    connection, and its static references."""
    root = ET.fromstring(dyd)
    model = next((m for m in root.iter(_NS + "blackBoxModel") if m.get("id") == model_id), None)
    references = {r.get("id") for r in model.iter(_NS + "macroStaticRef")} if model is not None else set()
    connectors = {mc.get("id"): mc for mc in root.iter(_NS + "macroConnector")}
    connected, static = set(), set()
    for connect in root.iter(_NS + "macroConnect"):
        connector = connectors.get(connect.get("connector"))
        if connector is None:
            continue
        for side, var in (("id1", "var1"), ("id2", "var2")):
            if connect.get(side) == model_id:
                connected |= {c.get(var) for c in connector.iter(_NS + "connect") if "@" not in c.get(var, "@")}
    for connect in root.findall(_NS + "connect"):
        for side, var in (("id1", "var1"), ("id2", "var2")):
            if connect.get(side) == model_id and connect.get(var):
                connected.add(connect.get(var))
    for reference in root.iter(_NS + "macroStaticReference"):
        if reference.get("id") in references:
            static |= {r.get("var") for r in reference.iter(_NS + "staticRef") if r.get("var")}
    if model is not None:
        static |= {r.get("var") for r in model.findall(_NS + "staticRef") if r.get("var")}
    return connected, static


# ── API side ──────────────────────────────────────────────────────────────────

def ddb_libraries(exe: str) -> list[str]:
    """Libraries of a Dynawo's ddb (those with a .desc.xml)."""
    ddb = os.path.join(os.path.dirname(exe), "ddb")
    return sorted(os.path.basename(p)[: -len(".desc.xml")] for p in glob.glob(os.path.join(ddb, "*.desc.xml")))


def declares(names: list[str], required: list[str]) -> bool:
    """Whether a .desc.xml declares each required variable: as is, expanded
    by Dynawo (`load_terminal` -> `load_terminal_V_re`…, a signal -> `…_value`),
    or as the signal of a required `…_value`."""
    return all(r in names or any(n.startswith(r + "_") for n in names)
               or (r.endswith("_value") and r[:-len("_value")] in names) for r in required)


def fits(symbols: tuple[list[str], list[str]], interface: dict) -> bool:
    variables, parameters = symbols
    return declares(variables, interface["variables"]) and set(interface["parameters"]) <= set(parameters)


def fitting_references(symbols: tuple[list[str], list[str]], references: dict[str, dict]) -> list[str]:
    """Built-in models whose interface a library declares as is, one per
    distinct interface, the largest first."""
    fitting = sorted((m for m, i in references.items() if "error" not in i and fits(symbols, i)),
                     key=lambda m: -len(references[m]["variables"]))
    distinct: dict[tuple, str] = {}
    for m in fitting:
        distinct.setdefault((tuple(references[m]["variables"]), tuple(references[m]["parameters"])), m)
    return list(distinct.values())


def fits_a_larger_category(symbols: tuple[list[str], list[str]], interface: dict, category: str,
                           interfaces: dict[str, dict]) -> bool:
    """Whether a library fitting `interface` also fits a category of the same
    kind needing strictly more (a SignalN generator fits the simplified
    generators too, but needs its generator_N connected)."""
    automation = interfaces.get(category, {}).get("automation", False)
    return any(c != category and "error" not in i and i.get("automation", False) == automation
               and set(interface["variables"]) < set(i["variables"]) and fits(symbols, i)
               for c, i in interfaces.items())


def _core(name: str) -> str:
    return name[: -len("_value")] if name.endswith("_value") else name


# Suffixes Dynawo adds to a connector's name: those of a pin, and of a signal.
_EXPANSIONS = ("_V_re", "_V_im", "_i_re", "_i_im", "_value")


def connectable(variables: list[str]) -> list[str]:
    """Names a connection can use for these declared variables: each, and the
    connectors Dynawo expands (`GFL_terminal` for `GFL_terminal_V_re`…)."""
    names = set(variables)
    for v in variables:
        names |= {v[: -len(suffix)] for suffix in _EXPANSIONS if v.endswith(suffix)}
    return sorted(names)


def suggest(name: str, targets: list[str]) -> str | None:
    """The target sharing the longest ending with `name` (`WTG4A_injector_running`
    -> `GFL_running`), the shortest one on a tie; None without a common ending.
    A `…_value` signal keeps its suffix."""
    words = _core(name).split("_")

    def score(target: str) -> tuple[int, int]:
        other = _core(target).split("_")
        common = 0
        while common < min(len(words), len(other)) and words[-1 - common] == other[-1 - common]:
            common += 1
        return common, -len(other)
    best = max(sorted(targets), key=score, default=None)
    if best is None or score(best)[0] == 0:
        return None
    return _core(best) + ("_value" if name.endswith("_value") else "")


def _unprefixed(names: list[str]) -> tuple[str, ...]:
    return tuple(n.split("_", 1)[-1] for n in names)


def reference_groups(symbols: tuple[list[str], list[str]], references: dict[str, dict]) -> list[dict]:
    """The built-in models of a category a library could be generated as,
    grouped by what PowSyBl uses of them whatever their prefix, the most
    promising first: {reference, similar, connections, missing, unconnected,
    guesses, usable}.

    `missing`: connections with no library variable to suggest (the group
    cannot be used); `unconnected`: library variables ending like a connection
    of the category, and no deeper, for a kind of connection the group does not
    make (`GFL_omegaRefPu` with a group not connecting a frequency);
    `guesses`: suggestions that are not the reference's own names."""
    targets = connectable(symbols[0])
    usable = {m: i for m, i in references.items() if "error" not in i}
    connected = [_core(v).split("_") for i in usable.values() for v in i["connected"]]
    depth = max((len(words) for words in connected), default=0)
    connectors = {e: t for e in sorted({words[-1] for words in connected})
                  if (t := suggest(e, targets)) and len(_core(t).split("_")) <= depth}
    groups: dict[tuple, list[str]] = {}
    for m, i in usable.items():
        groups.setdefault(tuple(_unprefixed(i[k]) for k in ("connected", "static", "parameters")), []).append(m)
    ranked = []
    for models in groups.values():
        suggested = {v: suggest(v, targets) for v in usable[models[0]]["connected"]}
        missing = [v for v, t in suggested.items() if t is None]
        kinds = sorted({_core(v).split("_")[-1] for v in suggested})
        ranked.append({
            "reference": models[0], "similar": models[1:], "connections": kinds,
            "missing": missing, "unconnected": [t for e, t in connectors.items() if e not in kinds],
            "guesses": sum(t is not None and t != v for v, t in suggested.items()), "usable": not missing,
        })
    return sorted(ranked, key=lambda g: (not g["usable"], len(g["unconnected"]), g["guesses"],
                                         -len(g["connections"]), g["reference"]))


def mapping_issues(interface: dict, mapping: dict[str, str | None], parameters: dict[str, str | None],
                   symbols: tuple[list[str], list[str]]) -> list[str]:
    """What is wrong with a mapping of the reference's interface onto a library."""
    variables, lib_parameters = symbols
    issues = [f"{v}: a connection needs a variable of the library" for v in interface["connected"] if not mapping.get(v)]
    issues += [f"{v}: not mapped" for v in interface["static"] if v not in mapping]
    issues += [f"{v} -> {t}: not declared by the library" for v, t in mapping.items()
               if t and not declares(variables, [t])]
    issues += [f"{p} -> {t}: not a parameter of the library" for p, t in parameters.items()
               if t and t not in lib_parameters]
    return issues


def load_shared() -> list[dict]:
    try:
        with open(SHARED_PATH, encoding="utf-8") as fh:
            return json.load(fh).get("models", [])
    except (OSError, ValueError):
        return []


def save_shared(models: list[dict]) -> None:
    with _shared_lock:
        os.makedirs(os.path.dirname(SHARED_PATH), exist_ok=True)
        tmp = SHARED_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"models": models}, fh, indent=2)
        os.replace(tmp, SHARED_PATH)


def with_custom_models(catalogue: list[dict], models: list[dict]) -> list[dict]:
    """The catalogue with the added models in their categories (flag `custom`);
    those added before mappings existed are left out."""
    added: dict[str, list[dict]] = {}
    for m in models:
        if m.get("reference"):
            added.setdefault(m["category"], []).append(
                {"name": m["lib"], "description": m.get("doc", ""), "custom": "shared" if m.get("shared") else "live"})
    return [{**c, "models": c["models"] + sorted(added[c["name"]], key=lambda m: m["name"])}
            if c["name"] in added else c for c in catalogue]
