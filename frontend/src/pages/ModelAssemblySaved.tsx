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
import { Alert, Button, Checkbox, Collapse, Modal, Popconfirm, Space, Table, Tag, Tooltip, Typography, theme } from 'antd'
import { DeleteOutlined, FolderOpenOutlined } from '@ant-design/icons'
import client from '../api/client'
import { errorDetail } from '../api/errors'
import { savedState, shortName, type SavedModel } from './modelAssembly'

const { Text } = Typography

const API = '/model-assembly/saved'

interface Props {
  version: number  // asked again when it changes
  busy: boolean
  current: string | null  // the one on the page
  replaces: boolean  // opening one replaces an assembly of the page
  onOpen: (name: string) => void
  onDeleted: (name: string) => void
}

/** The saved models, with their state for the selected Dynawo. */
export default function ModelAssemblySaved({ version, busy, current, replaces, onOpen, onDeleted }: Props) {
  const { token } = theme.useToken()
  const [models, setModels] = useState<SavedModel[]>([])
  const [error, setError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState<SavedModel | null>(null)
  const [fromDynawo, setFromDynawo] = useState(false)

  useEffect(() => {
    let dropped = false
    client.get<{ models: SavedModel[] }>(API)
      .then(res => { if (!dropped) { setModels(res.data.models); setError(null) } })
      .catch(err => { if (!dropped) setError(errorDetail(err, 'Could not read the saved models')) })
    return () => { dropped = true }
  }, [version])

  const inDynawo = deleting?.state === 'compiled' || deleting?.state === 'changed'
  const remove = async () => {
    if (!deleting) return
    const { name } = deleting
    setDeleting(null)
    try {
      const res = await client.delete<{ models: SavedModel[] }>(`${API}/${name}`, { params: { from_dynawo: inDynawo && fromDynawo } })
      setModels(res.data.models)
      setError(null)
      onDeleted(name)
    } catch (err) {
      setError(errorDetail(err, `${name} could not be deleted`))
    }
  }

  const openButton = (model: SavedModel) => {
    const button = (onClick?: () => void) => (
      <Button size="small" icon={<FolderOpenOutlined />} disabled={busy} onClick={onClick} aria-label={`Open ${model.name}`}>Open</Button>
    )
    return replaces ? (
      <Popconfirm title={`Open ${model.name}?`} description="It replaces the assembly on the page; what is not saved is lost."
        okText="Open" onConfirm={() => onOpen(model.name)}>{button()}</Popconfirm>
    ) : button(() => onOpen(model.name))
  }

  if (models.length === 0 && !error) return null
  return (
    <div data-kind="saved" style={{ marginBottom: 16 }}>
      <Collapse style={{ background: token.colorBgContainer }} items={[{
        key: 'saved',
        label: <Text strong>Saved models</Text>,
        extra: <Text type="secondary">{models.length}</Text>,
        children: (
          <Space orientation="vertical" style={{ width: '100%' }} size={8}>
            {error && <Alert type="error" showIcon description={error} />}
            <Table<SavedModel> size="small" rowKey="name" dataSource={models} pagination={{ pageSize: 10, hideOnSinglePage: true }} columns={[
              { title: 'Name', render: (_, m) => <Space>{m.name}{m.name === current && <Tag>on the page</Tag>}</Space> },
              { title: 'Models', render: (_, m) => <Tooltip title={m.models.join(', ')}>{m.models.map(shortName).join(', ')}</Tooltip> },
              { title: 'In the selected Dynawo', render: (_, m) => {
                const state = savedState(m)
                return <Tooltip title={state.help}><Tag color={state.color}>{state.label}</Tag></Tooltip>
              } },
              { title: 'Modelica folder', render: (_, m) => (m.default_folder ? <Text type="secondary">library of the Dynawo</Text>
                : <Tooltip title={m.folder_exists ? undefined : 'No longer exists'}>
                  <Text code delete={!m.folder_exists}>{m.folder}</Text></Tooltip>) },
              { title: 'Saved', render: (_, m) => new Date(m.saved).toLocaleString() },
              { title: '', render: (_, m) => (
                <Space>
                  {openButton(m)}
                  <Button size="small" type="text" icon={<DeleteOutlined />} aria-label={`Delete ${m.name}`}
                    onClick={() => { setFromDynawo(false); setDeleting(m) }} />
                </Space>
              ) },
            ]} />
          </Space>
        ),
      }]} />
      <Modal title={`Delete ${deleting?.name}?`} open={deleting !== null} okText="Delete" okButtonProps={{ danger: true }}
        onOk={remove} onCancel={() => setDeleting(null)}>
        <Space orientation="vertical">
          <Text>The saved assembly and the sources kept with it are deleted. Your own Modelica folder is not touched.</Text>
          {inDynawo && (
            <Checkbox checked={fromDynawo} onChange={e => setFromDynawo(e.target.checked)}>
              Also remove the compiled model from the selected Dynawo: the cases using it will no longer run with it
            </Checkbox>
          )}
          {inDynawo && !fromDynawo && <Text type="secondary">The compiled model stays in the Dynawo.</Text>}
        </Space>
      </Modal>
    </div>
  )
}
