//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { useMemo, useState } from 'react'
import { Alert, Button, Card, Empty, Input, Modal, Space, Spin, Tooltip, Tree, Typography, theme } from 'antd'
import { CopyOutlined, FolderOpenOutlined, PlusOutlined, ReloadOutlined, UndoOutlined } from '@ant-design/icons'
import DirectoryPicker from './DirectoryPicker'
import { isInside, modelTree, packageKeys, singlePackages, type DynawoSources, type FolderInfo, type ModelEntry, type TreeNode } from './modelAssembly'

const { Text } = Typography

interface FolderBarProps {
  folder: FolderInfo
  dynawoLibrary: string
  dynawoSources: DynawoSources | null
  busy: boolean
  copying: boolean  // the copy of the library is being set
  onCopying: (copying: boolean) => void
  onFolder: (path: string) => void  // empty: the library of the Dynawo
  onCopy: (parent: string, name: string) => void
  onReload: () => void
  onForgetSources: () => void
}

/** The folder the models are read from. */
export function FolderBar({
  folder, dynawoLibrary, dynawoSources, busy, copying, onCopying, onFolder, onCopy, onReload, onForgetSources,
}: FolderBarProps) {
  const [picking, setPicking] = useState(false)
  const [copyName, setCopyName] = useState('dynawo_library')
  const inDynawo = isInside(folder.folder, dynawoLibrary)
  const inSources = dynawoSources !== null && isInside(folder.folder, dynawoSources.modelica)
  return (
    <Card size="small" style={{ marginBottom: 16 }}>
      <Space orientation="vertical" style={{ width: '100%' }}>
        <Space wrap>
          <Text>Modelica folder</Text>
          <Text code>{folder.folder}</Text>
          {folder.default && <Text type="secondary">library of the selected Dynawo</Text>}
          {inSources && <Text type="secondary">library of {dynawoSources.built ? 'the sources of the selected Dynawo' : 'your Dynawo sources'}</Text>}
          <Button size="small" icon={<FolderOpenOutlined />} disabled={busy} onClick={() => setPicking(true)}>Choose…</Button>
          {!folder.default && (
            <Button size="small" icon={<UndoOutlined />} disabled={busy} onClick={() => onFolder('')}>Library of the Dynawo</Button>
          )}
          <Tooltip title="Read the files again, after changing them in OMEdit for instance">
            <Button size="small" icon={<ReloadOutlined />} loading={busy} onClick={onReload}>Reload</Button>
          </Tooltip>
        </Space>
        {!folder.default && folder.library_dir !== folder.folder && (
          <Text type="secondary" style={{ fontSize: 12 }}>Its models are added to the library in {folder.library_dir}</Text>
        )}
        {inDynawo && dynawoSources !== null && (
          <Text type="secondary" style={{ fontSize: 12 }}>
            {dynawoSources.built ? 'This Dynawo was built from sources: their library' : 'Your Dynawo sources have their own library'},
            in <Text code style={{ fontSize: 12 }}>{dynawoSources.modelica}</Text>
            {dynawoSources.built ? ', is the one to change.' : '.'}{' '}
            <Button size="small" type="link" icon={<FolderOpenOutlined />} style={{ padding: 0, height: 'auto', fontSize: 12 }}
              disabled={busy} onClick={() => onFolder(dynawoSources.modelica)}>
              Read the library of {dynawoSources.built ? 'its' : 'your'} sources
            </Button>
            {!dynawoSources.built && (
              <Tooltip title="Forget these sources for the selected Dynawo; they are asked again when adding to the sources">
                <Button size="small" type="link" style={{ padding: 0, height: 'auto', fontSize: 12, marginLeft: 8 }}
                  disabled={busy} onClick={onForgetSources}>
                  Forget
                </Button>
              </Tooltip>
            )}
          </Text>
        )}
        {inDynawo && (
          <Text type="secondary" style={{ fontSize: 12 }}>
            {dynawoSources?.built
              ? 'Changes made in this folder are overwritten at the next build of the sources, and every later assembly uses them.'
              : 'Changes made in this folder are lost if this Dynawo is installed again, and every later assembly uses them.'}{' '}
            <Button size="small" type="link" icon={<CopyOutlined />} style={{ padding: 0, height: 'auto', fontSize: 12 }}
              disabled={busy} onClick={() => onCopying(true)}>
              Make a copy to work on…
            </Button>
          </Text>
        )}
        {isInside(folder.folder, folder.library_dir) && (
          <Text type="secondary" style={{ fontSize: 12 }}>
            Changing a model of the library does not change the models already compiled in this Dynawo.
          </Text>
        )}
        {folder.problems.length > 0 && (
          <Alert type="warning" showIcon description={<>
            Files that cannot be read:
            <ul style={{ margin: '4px 0' }}>
              {folder.problems.map((p, i) => (
                <li key={i}>{p.file && <Text code>{p.file}{p.line ? `:${p.line}` : ''}</Text>} {p.message}</li>
              ))}
            </ul>
          </>} />
        )}
      </Space>
      <Modal title="Modelica folder" open={picking} footer={null} width={640} destroyOnHidden onCancel={() => setPicking(false)}>
        <Text type="secondary">
          The folder can be anywhere, not only in the selected Dynawo. A Dynawo library (a folder holding{' '}
          <Text code>Dynawo/package.mo</Text>, e.g. a copy, or <Text code>dynawo/sources/Models/Modelica</Text> of a
          Dynawo clone), or a folder of one, is read in place of the library of the selected Dynawo; the models of any
          other folder are added to it.
        </Text>
        <div style={{ marginTop: 12 }}>
          <DirectoryPicker initialPath={folder.folder} onCancel={() => setPicking(false)}
            onSelect={path => { setPicking(false); onFolder(path) }} />
        </div>
      </Modal>
      <Modal title="Copy of the library" open={copying} footer={null} width={640} destroyOnHidden onCancel={() => onCopying(false)}>
        <Space orientation="vertical" style={{ width: '100%' }}>
          <Text type="secondary">
            The Modelica library is copied to a new folder, which is then read in place of the one of the Dynawo. Choose
            where to make it.
          </Text>
          <Space>
            <Text>Name of the new folder</Text>
            <Input size="small" style={{ width: 260 }} value={copyName} onChange={e => setCopyName(e.target.value)} />
          </Space>
          <DirectoryPicker onCancel={() => onCopying(false)}
            onSelect={parent => { onCopying(false); onCopy(parent, copyName) }} />
        </Space>
      </Modal>
    </Card>
  )
}

interface ModelBrowserProps {
  models: ModelEntry[]
  loading: boolean
  onAdd: (model: string) => void
}

/** The models that can be added, by package. */
export function ModelBrowser({ models, loading, onAdd }: ModelBrowserProps) {
  const { token } = theme.useToken()
  const [search, setSearch] = useState('')
  const [opened, setOpened] = useState<string[] | null>(null)
  const tree = useMemo(() => modelTree(models, search), [models, search])
  const found = useMemo(() => packageKeys(tree), [tree])
  const searching = search.trim() !== ''
  const expanded = searching ? found : opened ?? singlePackages(tree)

  const title = (node: TreeNode) => {
    const { model } = node
    if (!model) return <Text>{node.label}</Text>
    return (
      <span title={`${model.name}\n${model.description}`} style={{ display: 'flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap' }}>
        <Button type="text" size="small" icon={<PlusOutlined style={{ color: token.colorPrimary }} />}
          aria-label={`Add ${model.name}`} onClick={e => { e.stopPropagation(); onAdd(model.name) }} />
        <Text>{node.label}</Text>
        <Text type="secondary" style={{ fontSize: 12 }}>{model.description}</Text>
      </span>
    )
  }

  return (
    <Card title="Models" size="small" style={{ height: '100%' }}
      extra={<Text type="secondary">{loading ? '' : `${models.length} models`}</Text>}>
      <Input.Search allowClear placeholder="Search by name or description" value={search}
        onChange={e => setSearch(e.target.value)} style={{ marginBottom: 8 }} />
      <Spin spinning={loading}>
        {tree.length === 0 && !loading
          ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No model" />
          : <Tree<TreeNode> blockNode style={{ overflowX: 'hidden' }} selectable={false} height={420} treeData={tree} titleRender={title} expandedKeys={expanded}
              expandAction="click"
              onExpand={keys => { if (!searching) setOpened(keys as string[]) }} />}
      </Spin>
    </Card>
  )
}
