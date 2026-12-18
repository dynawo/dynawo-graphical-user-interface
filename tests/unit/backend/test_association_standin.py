#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

import xml.etree.ElementTree as ET

from backend.association_par import for_powsybl
from backend.association_standin import stand_in_dyd, stand_in_values

NS = "{http://www.rte-france.com/dynawo}"

# As PowSyBl writes them: two WECC models sharing their connectors and static
# references, both connected to the frequency synchronizer, and an automation
# system connected directly.
DYD = b'''<dyn:dynamicModelsArchitecture xmlns:dyn="http://www.rte-france.com/dynawo">
  <dyn:blackBoxModel id="G1" lib="WTG4AWeccCurrentSource" parFile="m.par" parId="P" staticId="G1">
    <dyn:macroStaticRef id="MSR_WTG4AWeccCurrentSource"/>
  </dyn:blackBoxModel>
  <dyn:blackBoxModel id="G2" lib="WTG4AWeccCurrentSource" parFile="m.par" parId="P" staticId="G2">
    <dyn:macroStaticRef id="MSR_WTG4AWeccCurrentSource"/>
  </dyn:blackBoxModel>
  <dyn:blackBoxModel id="A1" lib="UnderVoltage" parFile="m.par" parId="U"/>
  <dyn:macroConnector id="MC_WTG4AWeccCurrentSource">
    <dyn:connect var1="WTG4A_terminal" var2="@STATIC_ID@@NODE@_ACPIN"/>
  </dyn:macroConnector>
  <dyn:macroConnector id="MC_OmegaRef">
    <dyn:connect var1="omegaRef_grp_@INDEX@_value" var2="WTG4A_omegaRefPu"/>
  </dyn:macroConnector>
  <dyn:macroStaticReference id="MSR_WTG4AWeccCurrentSource">
    <dyn:staticRef var="WTG4A_measurements_PPuSnRef" staticVar="p"/>
    <dyn:staticRef var="WTG4A_injector_state" staticVar="state"/>
  </dyn:macroStaticReference>
  <dyn:macroConnect connector="MC_WTG4AWeccCurrentSource" id1="G1" id2="NETWORK"/>
  <dyn:macroConnect connector="MC_WTG4AWeccCurrentSource" id1="G2" id2="NETWORK"/>
  <dyn:macroConnect connector="MC_OmegaRef" id1="FREQ_SYNC" index1="0" id2="G1"/>
  <dyn:macroConnect connector="MC_OmegaRef" id1="FREQ_SYNC" index1="1" id2="G2"/>
  <dyn:connect id1="A1" var1="underVoltage_UMonitoredPu" id2="G1" var2="WTG4A_terminal_V_re"/>
</dyn:dynamicModelsArchitecture>'''

PLANT = {"lib": "MyPlant", "reference": "WTG4AWeccCurrentSource",
         "mapping": {"WTG4A_terminal": "GFL_terminal", "WTG4A_omegaRefPu": "GFL_omegaRefPu",
                     "WTG4A_measurements_PPuSnRef": None, "WTG4A_injector_state": "GFL_state",
                     "WTG4A_terminal_V_re": "GFL_terminal_V_re"},
         "parameters": {"WTG4A_SNom": "GFL_SNom", "WTG4A_H": None}}


def _models(root) -> dict[str, ET.Element]:
    return {m.get("id"): m for m in root.iter(NS + "blackBoxModel")}


def _connector(root, model_id: str, other: str = "NETWORK") -> list[tuple[str, str]]:
    """The (var1, var2) of the connector between two models."""
    connect = next(c for c in root.iter(NS + "macroConnect")
                   if {c.get("id1"), c.get("id2")} == {model_id, other})
    connector = next(c for c in root.iter(NS + "macroConnector") if c.get("id") == connect.get("connector"))
    return [(c.get("var1"), c.get("var2")) for c in connector.iter(NS + "connect")]


def test_the_added_model_takes_the_place_of_its_reference_and_the_others_keep_theirs():
    dyd, missing = stand_in_dyd(DYD, {}, {"G1": PLANT})
    root = ET.fromstring(dyd)
    models = _models(root)

    assert missing == []
    assert models["G1"].get("lib") == "MyPlant"
    assert models["G2"].get("lib") == "WTG4AWeccCurrentSource"
    assert _connector(root, "G1") == [("GFL_terminal", "@STATIC_ID@@NODE@_ACPIN")]
    assert _connector(root, "G2") == [("WTG4A_terminal", "@STATIC_ID@@NODE@_ACPIN")]
    assert _connector(root, "G1", "FREQ_SYNC") == [("omegaRef_grp_@INDEX@_value", "GFL_omegaRefPu")]
    assert _connector(root, "G2", "FREQ_SYNC") == [("omegaRef_grp_@INDEX@_value", "WTG4A_omegaRefPu")]
    assert root.find(f"{NS}connect").get("var2") == "GFL_terminal_V_re"                # direct connection


def test_static_references_are_renamed_on_a_copy_and_dropped_when_mapped_to_none():
    root = ET.fromstring(stand_in_dyd(DYD, {}, {"G1": PLANT})[0])
    references = {r.get("id"): [(s.get("var"), s.get("staticVar")) for s in r.iter(NS + "staticRef")]
                  for r in root.iter(NS + "macroStaticReference")}
    used = {m: _models(root)[m].find(NS + "macroStaticRef").get("id") for m in ("G1", "G2")}

    assert references[used["G1"]] == [("GFL_state", "state")]
    assert references[used["G2"]] == [("WTG4A_measurements_PPuSnRef", "p"), ("WTG4A_injector_state", "state")]


def test_models_of_another_library_are_left_alone():
    dyd, missing = stand_in_dyd(DYD, {}, {"A1": PLANT})

    assert missing == []
    assert _models(ET.fromstring(dyd))["A1"].get("lib") == "UnderVoltage"


def test_automation_systems_are_found_by_their_id():
    timer = {"lib": "MyTimer", "reference": "UnderVoltage", "mapping": {"underVoltage_UMonitoredPu": "timer_U"}}
    root = ET.fromstring(stand_in_dyd(DYD, {"A1": timer}, {})[0])

    assert _models(root)["A1"].get("lib") == "MyTimer"
    assert root.find(f"{NS}connect").get("var1") == "timer_U"


def test_variables_no_mapping_covers_are_reported():
    partial = {**PLANT, "mapping": {"WTG4A_terminal": "GFL_terminal"}}
    _, missing = stand_in_dyd(DYD, {}, {"G1": partial})

    assert set(missing) == {"MyPlant: WTG4A_omegaRefPu", "MyPlant: WTG4A_measurements_PPuSnRef",
                            "MyPlant: WTG4A_injector_state", "MyPlant: WTG4A_terminal_V_re"}


PAR = b'''<parametersSet xmlns="http://www.rte-france.com/dynawo">
  <set id="Plant"><par type="DOUBLE" name="GFL_SNom" value="250"/></set>
</parametersSet>'''


def test_values_powsybl_reads_come_from_the_mapped_parameters_or_are_placeholders():
    values = stand_in_values(PAR, "Plant", PLANT)

    assert values == {"WTG4A_SNom": "250", "WTG4A_H": "1"}
    copy = ET.fromstring(for_powsybl(PAR, None, {"Plant": {**values, "GFL_SNom": "0"}}))
    assert {p.get("name"): p.get("value") for p in copy.iter(NS + "par")} == {
        "GFL_SNom": "250", "WTG4A_SNom": "250", "WTG4A_H": "1"}             # a value of the set is kept
