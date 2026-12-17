//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

const INT_RE = /^[+-]?\d+$/
const DOUBLE_RE = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/

/** Why `value` does not fit Dynawo type `type`, or null when it does.
 *  An empty value (still to fill) fits any type. */
export function valueError(value: string, type: string): string | null {
  const v = value.trim()
  if (!v) return null
  if (type === 'INT' && !INT_RE.test(v)) return 'Expected an integer'
  if (type === 'DOUBLE' && !DOUBLE_RE.test(v)) return 'Expected a number'
  return null
}

/** Whether a value typed in a parameter page is the one of the file, for a
 *  parameter of Dynawo type `type` (BOOL, INT, DOUBLE, STRING). Valid numbers
 *  compare by value ("1e-3" is "0.001"); anything else compares as text. */
export function valuesEqual(fileVal: string, widgetVal: string, type: string): boolean {
  const a = fileVal.trim()
  const b = widgetVal.trim()
  if (a === b || !a || !b) return a === b
  if (type === 'BOOL') return a.toLowerCase() === b.toLowerCase()
  if (type === 'STRING') return fileVal === widgetVal
  if ((type === 'INT' || type === 'DOUBLE') && !valueError(a, type) && !valueError(b, type))
    return Number(a) === Number(b)
  return false
}

/** Message of each changed parameter whose new value does not fit its type. */
export function invalidValues(
  pars: { name: string; type: string; value: string }[], formVals: Record<string, string>,
): Record<string, string> {
  const out: Record<string, string> = {}
  for (const p of pars) {
    const val = formVals[p.name] ?? p.value
    const err = valuesEqual(p.value, val, p.type) ? null : valueError(val, p.type)
    if (err) out[p.name] = err
  }
  return out
}
