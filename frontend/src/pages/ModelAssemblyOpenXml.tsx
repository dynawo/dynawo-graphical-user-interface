//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Input, Modal, Space, Spin, Table, Tag, Tooltip, Typography } from 'antd'
import { FolderOpenOutlined } from '@ant-design/icons'
import DirectoryPicker from './DirectoryPicker'
import client from '../api/client'
import { errorDetail } from '../api/errors'
import { searchXml, shortName, type Draft, type OpenedXml, type XmlFolder, type XmlModel } from './modelAssembly'

const { Text } = Typography

const API = '/model-assembly'

// Last folder chosen, listed again the next time.
const FOLDER_KEY = 'model_assembly_xml_folder'

interface Props {
  replaces: boolean  // opening a file replaces an assembly of the page
  last: string | null  // "path name" of the last one opened
  onClose: () => void
  onOpened: (draft: Draft, leftOut: string[], opened: string) => void
}

const keyOf = (model: XmlModel) => `${model.path} ${model.name}`

/** Opens an assembly from a file, or from a folder of them, such as the .xml of those shipped with Dynawo. */
export default function ModelAssemblyOpenXml({ replaces, last, onClose, onOpened }: Props) {
  const [remembered] = useState(() => localStorage.getItem(FOLDER_KEY))
  const [busy, setBusy] = useState(remembered !== null)
  const [error, setError] = useState<string | null>(null)
  const [folder, setFolder] = useState<XmlFolder | null>(null)
  const [search, setSearch] = useState('')
  // A file with several models, to choose from.
  const [several, setSeveral] = useState<{ path: string; models: string[] } | null>(null)

  const list = useCallback((path: string) =>
    client.post<XmlFolder>(`${API}/xml-folder`, { path }).then(res => {
      setFolder(res.data)
      if (res.data.models.length > 0) localStorage.setItem(FOLDER_KEY, path)
    }), [])

  useEffect(() => {
    if (remembered === null) return
    // A folder that is no longer there is forgotten.
    list(remembered).catch(() => localStorage.removeItem(FOLDER_KEY)).finally(() => setBusy(false))
  }, [remembered, list])

  const chooseFolder = (path: string) => {
    setBusy(true)
    setError(null)
    setSearch('')
    list(path).catch(err => setError(errorDetail(err, 'The folder could not be read'))).finally(() => setBusy(false))
  }

  const open = async (path: string, name: string | null = null) => {
    setBusy(true)
    setError(null)
    try {
      const { data } = await client.post<OpenedXml>(`${API}/open-xml`, { path, name })
      if (data.draft) onOpened(data.draft, data.left_out, `${path} ${name ?? data.models[0]}`)
      else setSeveral({ path, models: data.models })
    } catch (err) {
      setError(errorDetail(err, 'The file could not be opened'))
    } finally {
      setBusy(false)
    }
  }

  const back = () => { setSeveral(null); setFolder(null); setError(null) }
  const shown = folder ? searchXml(folder.models, search) : []
  return (
    <Modal title="Open an assembly" open footer={null} width={folder ? 1200 : 680} onCancel={onClose}>
      <Space orientation="vertical" style={{ width: '100%' }} size={12}>
        <Text type="secondary">
          The .xml of an assembled model, such as those in the sources of Dynawo: choose a file, or a folder to see all
          those it has. The file is not changed: the assembly is compiled under a name of its own.
        </Text>
        {replaces && <Alert type="warning" showIcon description="Opening one replaces the assembly on the page; what is not saved is lost." />}
        {error && <Alert type="error" showIcon description={error} />}
        <Spin spinning={busy}>
          {several && (
            <Space orientation="vertical">
              <Text>This file has several models:</Text>
              {several.models.map(name => <Button key={name} size="small" onClick={() => open(several.path, name)}>{name}</Button>)}
              <Button size="small" type="link" style={{ padding: 0 }} onClick={back}>Choose another file or folder</Button>
            </Space>
          )}
          {!several && folder && (
            <Space orientation="vertical" style={{ width: '100%' }} size={8}>
              <Space wrap>
                <Text code>{folder.folder}</Text>
                <Button size="small" icon={<FolderOpenOutlined />} onClick={back}>Choose another file or folder</Button>
              </Space>
              {folder.models.length === 0 ? <Alert type="info" showIcon description="No assembled model in the files of this folder." /> : (
                <>
                  <Input.Search allowClear placeholder="Search by name or model" value={search} onChange={e => setSearch(e.target.value)} />
                  <Table<XmlModel> size="small" rowKey={keyOf} dataSource={shown} scroll={{ y: 360 }} virtual pagination={false}
                    footer={() => <Text type="secondary">
                      {shown.length} of {folder.models.length} models
                      {folder.ignored.length > 0 && <Tooltip title={folder.ignored.slice(0, 20).join(', ')}>
                        {' '}· {folder.ignored.length} file{folder.ignored.length === 1 ? '' : 's'} without any
                      </Tooltip>}
                    </Text>}
                    columns={[
                      { title: 'Name', width: 520, ellipsis: true, render: (_, m) => (
                        <span title={m.name}>{keyOf(m) === last && <Tag color="blue">last opened</Tag>}{m.name}</span>
                      ) },
                      { title: 'Models', ellipsis: true, render: (_, m) => <span title={m.models.join('\n')}>{m.models.map(shortName).join(', ')}</span> },
                      { title: 'Connections', width: 120, dataIndex: 'connections', align: 'right' },
                      { title: 'In the Dynawo', width: 130, render: (_, m) => (m.in_dynawo ? 'yes' : '') },
                      { title: '', width: 80, render: (_, m) => (
                        <Button size="small" aria-label={`Open ${m.name}`} onClick={() => open(m.path, m.name)}>Open</Button>
                      ) },
                    ]} />
                </>
              )}
            </Space>
          )}
          {!several && !folder && !(busy && remembered !== null) && (
            <DirectoryPicker initialPath={remembered ?? undefined}
              fileFilter={name => /\.(xml|dyd)$/i.test(name) && !name.endsWith('.desc.xml')}
              onSelect={chooseFolder} onSelectFile={path => open(path)} onCancel={onClose} />
          )}
        </Spin>
      </Space>
    </Modal>
  )
}
