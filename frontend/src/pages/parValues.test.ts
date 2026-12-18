//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { describe, expect, it } from 'vitest'
import { invalidValues, valueError, valuesEqual } from './parValues'

describe('parameter value comparison', () => {
  it('compares numbers by value', () => {
    expect(valuesEqual('1e-3', '0.001', 'DOUBLE')).toBe(true)
    expect(valuesEqual('2', '+2', 'INT')).toBe(true)
    expect(valuesEqual('2', '3', 'DOUBLE')).toBe(false)
  })

  it('takes two values still to fill as unchanged', () => {
    // Both empty: not NaN against NaN, which would always look modified.
    expect(valuesEqual('', '', 'DOUBLE')).toBe(true)
    expect(valuesEqual('', '  ', 'INT')).toBe(true)
  })

  it('takes a value typed into an empty parameter, or cleared, as a change', () => {
    expect(valuesEqual('', '1', 'DOUBLE')).toBe(false)
    expect(valuesEqual('1', '', 'DOUBLE')).toBe(false)
  })

  it('compares booleans without case and strings exactly', () => {
    expect(valuesEqual('True', 'true', 'BOOL')).toBe(true)
    expect(valuesEqual('ABC', 'abc', 'STRING')).toBe(false)
    expect(valuesEqual('1e-3', '0.001', 'STRING')).toBe(false)
  })

  it('takes a value of the wrong type as a change, not as the number it starts with', () => {
    expect(valuesEqual('2', '2.5', 'INT')).toBe(false)
    expect(valuesEqual('2', '2.0', 'INT')).toBe(false)
    expect(valuesEqual('2', '2abc', 'DOUBLE')).toBe(false)
  })
})

describe('parameter value type check', () => {
  it('accepts values fitting the type, and empty ones', () => {
    for (const [v, t] of [['2', 'INT'], ['-3', 'INT'], ['1e-3', 'DOUBLE'], ['.5', 'DOUBLE'], ['', 'INT'], ['x', 'STRING']])
      expect(valueError(v, t)).toBeNull()
  })

  it('refuses values not fitting the type', () => {
    expect(valueError('2.5', 'INT')).toBe('Expected an integer')
    expect(valueError('2.0', 'INT')).toBe('Expected an integer')
    expect(valueError('1,5', 'DOUBLE')).toBe('Expected a number')
  })

  it('flags only the changed parameters whose value does not fit', () => {
    const pars = [
      { name: 'n', type: 'INT', value: '1' },
      { name: 'x', type: 'DOUBLE', value: '2' },
      { name: 'k', type: 'INT', value: '3' },
    ]
    expect(invalidValues(pars, { n: '1.5', x: '4', k: '3' })).toEqual({ n: 'Expected an integer' })
  })
})
