//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { Checkbox, Input, Typography } from 'antd'
import { valuesEqual } from './parValues'

/** Value of a parameter in an edit table: a checkbox for BOOL, else a text field
 *  marked when changed, and in red with `error` when the value does not fit the type. */
export default function ParValueInput({ par, value, error, onChange }: {
  par: { type: string; value: string }
  value: string
  error?: string
  onChange: (value: string) => void
}) {
  if (par.type === 'BOOL') {
    return <Checkbox checked={value.toLowerCase() === 'true'}
                     onChange={e => onChange(e.target.checked ? 'true' : 'false')} />
  }
  const dirty = !valuesEqual(par.value, value, par.type)
  return (
    <>
      <Input
        value={value}
        placeholder={par.value ? undefined : 'to fill'}
        status={error ? 'error' : !value ? 'warning' : undefined}
        style={{ width: '100%', borderColor: dirty && !error ? '#faad14' : undefined }}
        onChange={e => onChange(e.target.value)}
      />
      {error && <Typography.Text type="danger" style={{ fontSize: 12 }}>{error}</Typography.Text>}
    </>
  )
}
