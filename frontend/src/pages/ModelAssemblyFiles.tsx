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
import { Alert, Button, Checkbox, Collapse, Input, InputNumber, Modal, Select, Space, Spin, Table, Tag, Tooltip, Typography, theme } from 'antd'
import { EditOutlined } from '@ant-design/icons'
import client from '../api/client'
import { errorDetail, errorStatus } from '../api/errors'
import {
  extvarNeed, filesToWrite, isInside, mandatoryNeed, needOf, shortName, variableProblem, variablesToWrite, withNeed,
  type EditedVariable, type ExtvarReport, type FilesResponse, type FileState, type FileStates, type MandatoryReport, type Need,
  type Unit,
} from './modelAssembly'

const { Text } = Typography

const API = '/model-assembly/files'

const STATE: Record<FileState, string> = {
  ok: 'up to date', missing: 'no file', different: 'differs from the model', unreadable: 'unreadable', not_needed: 'no file',
}

const NEEDS: { value: Need; label: string }[] = [
  { value: 'connect', label: 'to connect' },
  { value: 'optional', label: 'optional' },
  { value: 'default', label: 'default value' },
]

const SOURCE = {
  file: { label: 'in the file', help: undefined },
  inherited: { label: 'not in the file', help: 'As the model it extends declares it' },
  model: { label: 'not in the file', help: 'Proposed from the model: to check' },
}

const TYPES = ['continuous', 'discrete', 'boolean', 'continuousArray', 'discreteArray'].map(t => ({ value: t, label: t }))

type FileKind = 'extvar' | 'mandatory'

interface EditorProps<T> {
  report: T
  onVariables: (variables: EditedVariable[]) => void
  variables: EditedVariable[]
}

function ExtvarEditor({ report, variables, onVariables }: EditorProps<ExtvarReport>) {
  const set = (id: string, change: (v: EditedVariable) => EditedVariable) =>
    onVariables(variables.map(v => (v.id === id ? change(v) : v)))
  return (
    <Space orientation="vertical" style={{ width: '100%' }} size={12}>
      <Text type="secondary">
        The variables whose equation is outside the model. Those to connect must be connected in the assembly or in the
        .dyd. Leave out a variable that has its equation in the model.
      </Text>
      {report.unknown.length > 0 && (
        <Alert type="warning" showIcon description={`No longer in the model, left out when writing: ${report.unknown.map(v => v.id).join(', ')}`} />
      )}
      {report.types.map(t => (
        <Alert key={t.id} type="warning" showIcon description={`${t.id}: ${t.file} in the file, ${t.model} in the model`} />
      ))}
      <Table size="small" rowKey="id" dataSource={variables} pagination={false} scroll={{ y: 380 }} columns={[
        { title: '', width: 40, render: (_, v) => (
          <Checkbox checked={v.declared} aria-label={`Declare ${v.id}`} onChange={e => set(v.id, w => ({ ...w, declared: e.target.checked }))} />
        ) },
        { title: 'Variable', dataIndex: 'id' },
        { title: 'Type', width: 170, render: (_, v) => (
          <Space size={4}>
            <Select size="small" style={{ width: 140 }} value={v.type} options={TYPES} disabled={!v.declared}
              onChange={type => set(v.id, w => ({ ...w, type, size: type.endsWith('Array') ? w.size : null }))} />
            {v.type.endsWith('Array') && (
              <InputNumber size="small" min={1} style={{ width: 60 }} value={v.size} disabled={!v.declared} aria-label={`Size of ${v.id}`}
                onChange={size => set(v.id, w => ({ ...w, size }))} />
            )}
          </Space>
        ) },
        { title: 'Without connection', width: 280, render: (_, v) => {
          const problem = v.declared ? variableProblem(v) : null
          return (
            <Space size={4}>
              <Select size="small" style={{ width: 130 }} value={needOf(v)} options={NEEDS} disabled={!v.declared}
                aria-label={`Need of ${v.id}`} onChange={need => set(v.id, w => withNeed(w, need))} />
              {v.default !== null && (
                <Input size="small" style={{ width: 80 }} value={v.default} disabled={!v.declared} aria-label={`Default value of ${v.id}`}
                  onChange={e => set(v.id, w => ({ ...w, default: e.target.value.trim() }))} />
              )}
              {problem && <Text type="danger" style={{ fontSize: 12 }}>{problem}</Text>}
            </Space>
          )
        } },
        { title: '', width: 110, render: (_, v) => (
          <Tooltip title={SOURCE[v.source].help}><Tag color={v.source === 'file' ? undefined : 'blue'}>{SOURCE[v.source].label}</Tag></Tooltip>
        ) },
      ]} />
    </Space>
  )
}

function MandatoryView({ report }: { report: MandatoryReport }) {
  const list = (parameters: { name: string }[]) => parameters.map(p => p.name).join(', ')
  return (
    <Space orientation="vertical" style={{ width: '100%' }} size={12}>
      <Text type="secondary">The parameters without value of the model, which the .par or the INIT model must give.</Text>
      {report.missing.length > 0 && (
        <Alert type="error" showIcon description={<>
          Not in the file: <Text strong>{list(report.missing)}</Text>.<br />
          As it is, those that neither the .par nor the INIT model gives silently take the value 0.
        </>} />
      )}
      {report.unknown.length > 0 && (
        <Alert type="info" showIcon description={`In the file only, left out when writing: ${list(report.unknown)}`} />
      )}
      <Table size="small" rowKey="name" dataSource={report.content} pagination={{ pageSize: 10, hideOnSinglePage: true }}
        columns={[{ title: 'Parameter', dataIndex: 'name' }, { title: 'Type', dataIndex: 'type' }]} />
    </Space>
  )
}

interface FileModalProps {
  name: string
  kind: FileKind
  dynawoLibrary: string
  onCopyLibrary: () => void
  onClose: () => void
  onWritten: () => void
}

/** A file of a model compared with the model, to be written when asked. */
function FileModal({ name, kind, dynawoLibrary, onCopyLibrary, onClose, onWritten }: FileModalProps) {
  const [files, setFiles] = useState<FilesResponse | null>(null)
  const [variables, setVariables] = useState<EditedVariable[]>([])
  const [error, setError] = useState<string | null>(null)
  const [writing, setWriting] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [confirming, setConfirming] = useState(false)

  useEffect(() => {
    let dropped = false
    client.get<FilesResponse>(API, { params: { name } })
      .then(res => {
        if (dropped) return
        setFiles(res.data)
        // An existing file may leave variables out on purpose.
        const extvar = res.data.extvar
        setVariables((extvar?.content ?? []).map(v => ({ ...v, declared: v.source === 'file' || extvar?.token === null })))
      })
      .catch(err => { if (!dropped) setError(errorDetail(err, 'The files could not be read')) })
    return () => { dropped = true }
  }, [name, attempt])

  const report = files?.[kind] ?? null
  const write = async () => {
    if (!report) return
    setConfirming(false)
    setWriting(true)
    setError(null)
    try {
      await client.put(`${API}/${kind}`, {
        name, token: report.token, ...(kind === 'extvar' ? { variables: variablesToWrite(variables) } : {}),
      })
      onWritten()
      onClose()
    } catch (err) {
      setError(errorDetail(err, 'The file could not be written'))
      // Changed meanwhile: show what it holds now.
      if (errorStatus(err) === 409) setAttempt(n => n + 1)
    } finally {
      setWriting(false)
    }
  }

  const ready = kind === 'extvar'
    ? variables.some(v => v.declared) && !variables.some(v => v.declared && variableProblem(v))
    : report !== null && ['missing', 'different', 'unreadable'].includes(report.state)
  const inDynawo = report !== null && isInside(report.path, dynawoLibrary)
  const replaces = inDynawo && report.token !== null
  return (
    <Modal title={`${kind === 'extvar' ? 'External variables' : 'Mandatory parameters'} of ${shortName(name)}`} open width={820}
      onCancel={onClose} okText={report?.token === null ? 'Create the file' : 'Write the file'} onOk={() => (replaces ? setConfirming(true) : write())} confirmLoading={writing}
      okButtonProps={{ disabled: !ready }}>
      <Space orientation="vertical" style={{ width: '100%' }} size={12}>
        {error && <Alert type="error" showIcon description={error} />}
        {report && <Space wrap><Text code>{report.path}</Text><Tag>{STATE[report.state]}</Tag></Space>}
        {inDynawo && (
          <Text type="secondary" style={{ fontSize: 12 }}>
            This file is in the selected Dynawo: it is lost if this Dynawo is installed again.
          </Text>
        )}
        {!files && !error && <Spin />}
        {files?.extvar && kind === 'extvar' && <ExtvarEditor report={files.extvar} variables={variables} onVariables={setVariables} />}
        {files && kind === 'mandatory' && <MandatoryView report={files.mandatory} />}
      </Space>
      <Modal title="Replace a file of the Dynawo?" open={confirming} onCancel={() => setConfirming(false)} footer={[
        <Button key="cancel" onClick={() => setConfirming(false)}>Cancel</Button>,
        <Button key="copy" onClick={() => { onClose(); onCopyLibrary() }}>Make a copy to work on…</Button>,
        <Button key="replace" danger type="primary" onClick={write}>Replace</Button>,
      ]}>
        The file in the selected Dynawo is replaced and no backup is kept: every later assembly using{' '}
        {shortName(name)} gets the new one.
      </Modal>
    </Modal>
  )
}

interface Props {
  units: Unit[]
  connected: Set<string> | null  // connected "unit.variable", null while not known
  reading: number  // asked again when it changes
  dynawoLibrary: string
  onCopyLibrary: () => void
  onWritten: () => void
  onCount: (count: number) => void  // files to write
}

/** The .extvar and .mandatoryParam of the models of the assembly. */
export default function ModelAssemblyFiles({ units, connected, reading, dynawoLibrary, onCopyLibrary, onWritten, onCount }: Props) {
  const [files, setFiles] = useState<FileStates[]>([])
  const [error, setError] = useState<string | null>(null)
  const { token } = theme.useToken()
  const [opened, setOpened] = useState<{ name: string; kind: FileKind } | null>(null)
  const wanted = JSON.stringify(units)

  useEffect(() => {
    let dropped = false
    client.post<{ files: FileStates[] }>(API, { units: JSON.parse(wanted) })
      .then(res => { if (!dropped) { setFiles(res.data.files); setError(null) } })
      .catch(err => { if (!dropped) setError(errorDetail(err, 'Could not read the files of the models')) })
    return () => { dropped = true }
  }, [wanted, reading])

  const count = connected ? filesToWrite(files, units, connected) : 0
  useEffect(() => onCount(count), [count, onCount])
  const [folded, setFolded] = useState<boolean | null>(null)  // null: open when there is a file to write
  const open = folded === null ? count > 0 : !folded
  const cell = (file: FileStates, kind: FileKind) => {
    const state = file[kind]
    if (state === null) return null
    const need = kind === 'mandatory' ? mandatoryNeed(file) : connected && extvarNeed(file, units, connected)
    const missing = state === 'missing' || state === 'not_needed'
    return (
      <Space size={0} wrap>
        {need ? <Tag color="red">to write</Tag> : <Tag color={missing ? undefined : 'green'}>{missing ? 'not needed' : 'nothing to do'}</Tag>}
        <Button size="small" type="text" icon={<EditOutlined />} aria-label={`${kind} of ${file.name}`}
          onClick={() => setOpened({ name: file.name, kind })} />
        {need && <Text type="danger" style={{ fontSize: 12 }}>{need}</Text>}
      </Space>
    )
  }
  return (
    <div data-kind="files" style={{ marginBottom: 16 }}>
      <Collapse activeKey={open ? ['files'] : []} onChange={keys => setFolded(keys.length === 0)} items={[{
        key: 'files',
        label: <Text strong>Files of the models</Text>,
        extra: <Text type={count ? 'danger' : 'secondary'}>{count ? `${count} to write` : 'nothing to do'}</Text>,
        children: (
          <Space orientation="vertical" style={{ width: '100%' }} size={8}>
            {error && <Alert type="error" showIcon description={error} />}
            <Table<FileStates> size="small" rowKey="name" dataSource={files} pagination={false} columns={[
              { title: 'Model', render: (_, f) => <Tooltip title={f.name}>{shortName(f.name)}</Tooltip> },
              { title: '.extvar', render: (_, f) => (f.error ? <Text type="danger" style={{ fontSize: 12 }}>{f.error}</Text> : cell(f, 'extvar')) },
              { title: '.mandatoryParam', render: (_, f) => cell(f, 'mandatory') },
            ]} />
          </Space>
        ),
      }]} style={{ background: token.colorBgContainer }} />
      {opened && (
        <FileModal key={`${opened.kind} ${opened.name}`} {...opened} dynawoLibrary={dynawoLibrary} onCopyLibrary={onCopyLibrary}
          onClose={() => setOpened(null)} onWritten={onWritten} />
      )}
    </div>
  )
}
