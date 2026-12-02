//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { Fragment, useMemo, useState } from 'react'
import { Alert, Button, Card, Collapse, Empty, Select, Space, Tag, Tooltip, Typography, theme } from 'antd'
import { DeleteOutlined, PlusOutlined, UndoOutlined } from '@ant-design/icons'
import {
  buildConnections, byUnit, candidateGroups, canJoin, choose, connectedPorts, isChosen, isMainRow, portKey, rowKey, sourceOf, splitPort,
  shortName, staleChoices,
  type Choices, type Connection, type ConnectionKind, type Connector, type ModelInfo, type PlacedIssue, type Row, type Unit,
} from './modelAssembly'

const { Text } = Typography

const OPEN = ''

// What an input that is not connected becomes.
const STATE: Record<string, { label: string; color?: string; help: string }> = {
  to_connect: { label: 'to connect in the .dyd', color: 'blue', help: 'Left to the .dyd of the cases using this model' },
  optional: { label: 'optional', help: 'Can be left unconnected' },
  default: { label: 'default value', help: 'Has a default value in the .extvar of its model' },
  undeclared: { label: 'not in the .extvar', color: 'orange', help: 'The .extvar of its model does not declare it' },
  no_extvar: { label: 'no .extvar', color: 'orange', help: 'Its model has no .extvar file' },
}

interface Props {
  kind: ConnectionKind
  title: string
  rows: Row[]
  units: Unit[]
  choices: Choices
  manual: Connection[]
  models: Record<string, ModelInfo>  // by unit
  issues: PlacedIssue[]
  onChoices: (choices: Choices) => void
  onManual: (manual: Connection[]) => void
}

const descriptionOf = (option: object): string | undefined =>
  'description' in option && typeof option.description === 'string' ? option.description : undefined

function Messages({ issues }: { issues: PlacedIssue[] }) {
  return issues.map((issue, i) => (
    <div key={i}><Text type={issue.level === 'error' ? 'danger' : 'warning'} style={{ fontSize: 12 }}>{issue.message}</Text></div>
  ))
}

/** Connections between the models of the assembly, or between their INIT models. */
export default function ModelAssemblyConnections({
  kind, title, rows, units, choices, manual, models, issues, onChoices, onManual,
}: Props) {
  const { token } = theme.useToken()
  const init = kind === 'initConnect'
  const built = useMemo(() => buildConnections(rows, choices, manual), [rows, choices, manual])
  const connected = useMemo(() => connectedPorts(built), [built])
  const stale = useMemo(() => staleChoices(rows, choices, new Set(Object.keys(models))), [rows, choices, models])
  const [adding, setAdding] = useState<{ from?: string; to?: string } | null>(null)

  const main = rows.filter(r => isMainRow(r, choices, connected, init))
  const others = rows.filter(r => !main.includes(r))
  const own = issues.filter(i => i.kind === kind)

  const connectors = useMemo(() => new Map<string, Connector>(Object.entries(models).flatMap(([unit, model]) =>
    model.connectors.map(c => [portKey(unit, c.name), c] as const))), [models])
  const portOptions = (accept: (port: string, c: Connector) => boolean) => Object.entries(models).map(([unit, model]) => ({
    label: unit,
    options: model.connectors.filter(c => accept(portKey(unit, c.name), c)).map(c => {
      const port = portKey(unit, c.name)
      return { value: port, label: `${port} (${c.direction ?? c.type})`, title: c.description }
    }),
  })).filter(group => group.options.length > 0)

  const line = (row: Row) => {
    const key = rowKey(row)
    const source = sourceOf(row, choices)
    const groups = candidateGroups(row)
    const known = source === null || groups.some(g => g.ports.includes(source))
    const state = row.state ? STATE[row.state] : undefined
    const options = [
      { label: 'Not connected', options: [{ value: OPEN, label: 'not connected here' }] },
      ...groups.map(g => ({
        label: g.label,
        options: g.ports.map(p => ({ value: p, label: p, description: connectors.get(p)?.description })),
      })),
      ...(known || source === null ? [] : [{ label: 'No longer possible', options: [{ value: source, label: source }] }]),
    ]
    const rowIssues = own.filter(issue => issue.row === key)
    return (
      <tr key={key} data-row={key}>
        <td style={{ padding: '4px 12px 4px 16px', verticalAlign: 'top', maxWidth: 360 }}>
          <Text style={{ lineHeight: '24px' }}>{row.connector.name}</Text>
          {row.connector.description && (
            <div><Text type="secondary" style={{ fontSize: 12 }}>{row.connector.description}</Text></div>
          )}
        </td>
        <td style={{ padding: '4px 8px 4px 0', verticalAlign: 'top' }}>
          <Tooltip title={row.connector.direction === 'input' ? 'Its value comes from' : 'Joined with'}>
            <Text type="secondary" style={{ lineHeight: '24px', fontSize: 16 }}>{row.connector.direction === 'input' ? '←' : '↔'}</Text>
          </Tooltip>
        </td>
        <td style={{ padding: '4px 12px 4px 0', width: 380, verticalAlign: 'top' }}>
          <Select size="small" style={{ width: '100%' }} showSearch value={source ?? OPEN} options={options}
            status={rowIssues.some(i => i.level === 'error') ? 'error' : undefined}
            popupMatchSelectWidth={false} aria-label={`Source of ${key}`}
            optionRender={o => (
              <div>
                <div>{o.data.label}</div>
                {descriptionOf(o.data) && <Text type="secondary" style={{ fontSize: 12 }}>{descriptionOf(o.data)}</Text>}
              </div>
            )}
            onChange={v => onChoices(choose(row, v === OPEN ? null : v, choices))} />
          <Messages issues={rowIssues} />
        </td>
        <td style={{ padding: '4px 0', verticalAlign: 'top' }}>
          <Space size={4}>
            {isChosen(row, choices) ? (
              <Tooltip title={row.proposed ? `Back to the proposal: ${portKey(row.proposed.unit, row.proposed.variable)}` : 'Back to not connected'}>
                <Button size="small" type="text" icon={<UndoOutlined />} aria-label={`Back to the proposal for ${key}`}
                  onClick={() => onChoices(choose(row, row.proposed ? portKey(row.proposed.unit, row.proposed.variable) : null, choices))} />
              </Tooltip>
            ) : source !== null && <Tag color="green">proposed</Tag>}
            {source === null && connected.has(key) && <Tag>connected by another line</Tag>}
            {source === null && !connected.has(key) && state && (
              <Tooltip title={state.help}><Tag color={state.color}>{state.label}</Tag></Tooltip>
            )}
            {source === null && !connected.has(key) && init && row.connector.direction === 'input' && (
              <Tooltip title="An input of an INIT model with no value: the model will not compile unless it is connected">
                <Tag color="orange">not connected</Tag>
              </Tooltip>
            )}
          </Space>
        </td>
      </tr>
    )
  }

  // A unit, then the lines of its variables.
  const header = (unit: string) => {
    const of = units.find(u => u.id === unit)
    const model = models[unit]
    const name = model?.name ?? (init ? of?.init : of?.model) ?? ''
    return (
      <tr key={`unit ${unit}`} data-unit-header={unit}>
        <td colSpan={4} style={{ padding: '10px 0 2px', borderBottom: `1px solid ${token.colorSplit}` }}>
          <Space size={6} wrap>
            <Text strong>{unit}</Text>
            <Tooltip title={name}><Text>— {shortName(name)}</Text></Tooltip>
            {model?.description && <Text type="secondary">({model.description})</Text>}
            {init && of && <Text type="secondary" style={{ fontSize: 12 }}>· INIT of {shortName(of.model)}</Text>}
          </Space>
        </td>
      </tr>
    )
  }
  const table = (lines: Row[]) => (
    <div style={{ overflowX: 'auto' }}>
      <table style={{ borderCollapse: 'collapse' }}><tbody>
        {byUnit(lines, units).map(group => (
          <Fragment key={group.unit}>{header(group.unit)}{group.rows.map(line)}</Fragment>
        ))}
      </tbody></table>
    </div>
  )

  const from = adding?.from ? connectors.get(adding.from) : undefined
  return (
    <Card title={title} size="small" style={{ marginBottom: 16 }} data-kind={kind}
      extra={<Text type="secondary">{built.length} connection{built.length === 1 ? '' : 's'}</Text>}>
      <Space orientation="vertical" style={{ width: '100%' }} size={12}>
        {own.filter(i => i.index === null).map((issue, i) => (
          <Alert key={i} type={issue.level} showIcon description={issue.message} />
        ))}
        {stale.length > 0 && (
          <Alert type="warning" showIcon description={<>
            Connections on variables that no longer exist: {stale.map(k => choices[k] === null ? k : `${k} – ${choices[k]}`).join(', ')}.
          </>} action={
            <Button size="small" onClick={() => onChoices(Object.fromEntries(Object.entries(choices).filter(([k]) => !stale.includes(k))))}>
              Forget them
            </Button>
          } />
        )}
        {main.length > 0 ? table(main) : !manual.length && (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={init ? 'No input in the INIT models' : 'No input to connect'} />
        )}
        {manual.map((c, i) => (
          <div key={i}>
            <Space size={8}>
              <Text>{c.id1}.{c.var1}</Text><Text type="secondary">–</Text><Text>{c.id2}.{c.var2}</Text>
              <Tag>added by hand</Tag>
              <Button size="small" type="text" icon={<DeleteOutlined />} aria-label={`Remove ${c.id1}.${c.var1} – ${c.id2}.${c.var2}`}
                onClick={() => onManual(manual.filter((_, j) => j !== i))} />
            </Space>
            <Messages issues={own.filter(issue => issue.manual === i)} />
          </div>
        ))}
        {adding ? (
          <Space wrap>
            <Select size="small" style={{ width: 300 }} showSearch placeholder="variable" value={adding.from}
              popupMatchSelectWidth={false} options={portOptions(() => true)} onChange={v => setAdding({ from: v })} />
            <Text type="secondary">–</Text>
            <Select size="small" style={{ width: 300 }} showSearch placeholder="variable" value={adding.to} disabled={!from}
              popupMatchSelectWidth={false} options={portOptions((port, c) => !!from && port !== adding.from && canJoin(from, c))}
              onChange={v => setAdding({ ...adding, to: v })} />
            <Button size="small" type="primary" disabled={!adding.from || !adding.to} onClick={() => {
              const [id1, var1] = splitPort(adding.from!)
              const [id2, var2] = splitPort(adding.to!)
              onManual([...manual, { id1, var1, id2, var2 }])
              setAdding(null)
            }}>Add</Button>
            <Button size="small" onClick={() => setAdding(null)}>Cancel</Button>
          </Space>
        ) : (
          <Button size="small" type="dashed" icon={<PlusOutlined />} disabled={connectors.size === 0} onClick={() => setAdding({})}>
            Add a connection by hand
          </Button>
        )}
        {others.length > 0 && (
          <Collapse size="small" items={[{
            key: 'others',
            label: init ? `Other variables without direction (${others.length})` : `Optional inputs, inputs with a default value, terminals (${others.length})`,
            children: table(others),
          }]} />
        )}
      </Space>
    </Card>
  )
}
