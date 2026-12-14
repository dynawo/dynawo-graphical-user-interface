//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { useEffect, useState } from 'react'
import { Alert, Card, Collapse, Space, Table, Tag, Typography } from 'antd'
import client from '../api/client'
import { errorDetail } from '../api/errors'
import type { Unit, UnitParameters } from './modelAssembly'

const { Text } = Typography

interface Props {
  units: Unit[]
  reading: number  // asked again when it changes
}

/** The parameters a .par will have to give, for information. */
export default function ModelAssemblyParameters({ units, reading }: Props) {
  const [found, setFound] = useState<UnitParameters[]>([])
  const [error, setError] = useState<string | null>(null)
  const wanted = JSON.stringify(units)

  useEffect(() => {
    let dropped = false
    client.post<{ units: UnitParameters[] }>('/model-assembly/parameters', { units: JSON.parse(wanted) })
      .then(res => { if (!dropped) { setFound(res.data.units); setError(null) } })
      .catch(err => { if (!dropped) setError(errorDetail(err, 'Could not read the parameters')) })
    return () => { dropped = true }
  }, [wanted, reading])

  const total = found.reduce((n, u) => n + u.parameters.length, 0)
  return (
    <Card title="Parameters to give" size="small" style={{ marginBottom: 16 }} data-kind="parameters"
      extra={<Text type="secondary">{total} parameter{total === 1 ? '' : 's'}</Text>}>
      <Space orientation="vertical" style={{ width: '100%' }} size={8}>
        {error && <Alert type="error" showIcon description={error} />}
        <Text type="secondary" style={{ fontSize: 12 }}>
          What the .par of a case using this model will have to give. Nothing to fill here.
        </Text>
        <Collapse size="small" items={found.map(u => ({
          key: u.unit,
          label: <>{u.unit} <Text type="secondary">{u.error ? 'cannot be read' : u.parameters.length}</Text></>,
          children: u.error ? <Text type="danger">{u.error}</Text> : (
            <Table size="small" rowKey="name" dataSource={u.parameters} pagination={{ pageSize: 20, hideOnSinglePage: true }}
              columns={[
                { title: 'Name in the .par', dataIndex: 'name' },
                { title: 'Type', dataIndex: 'type' },
                { title: 'Description', dataIndex: 'description' },
                { title: '', dataIndex: 'init', render: (init: boolean) => init && <Tag>INIT model</Tag> },
              ]} />
          ),
        }))} />
      </Space>
    </Card>
  )
}
