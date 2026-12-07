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
import { Alert, Button, Checkbox, Collapse, Input, Modal, Space, Spin, Tag, Typography, theme } from 'antd'
import { FolderOpenOutlined } from '@ant-design/icons'
import DirectoryPicker from './DirectoryPicker'
import client from '../api/client'
import { errorDetail, errorStatus } from '../api/errors'
import { changesSources, chosenFixes, type SourceLine, type SourcesPlan } from './modelAssembly'

const { Text } = Typography

const API = '/model-assembly/sources'

// Last source tree chosen.
const FOLDER_KEY = 'model_assembly_sources'

interface Props {
  assembly: string  // JSON of the assembly
  name: string
  built: string | null  // the sources the selected Dynawo was built from
  onClose: () => void
}

/** A line added, with those around it. */
function Added({ lines }: { lines: SourceLine[] }) {
  const { token } = theme.useToken()
  return (
    <pre style={{ fontSize: 12, margin: '4px 0 0', padding: 8, overflowX: 'auto', background: token.colorFillQuaternary }}>
      {lines.map((line, i) => (
        <div key={i} style={line.added ? { background: token.colorSuccessBg, color: token.colorSuccessText } : undefined}>
          {line.added ? '+' : ' '} {line.text}
        </div>
      ))}
    </pre>
  )
}

/** Adds the assembly to a Dynawo source tree: shows the changes, then makes them. */
export default function ModelAssemblySources({ assembly, name, built, onClose }: Props) {
  // Starts with the sources of the selected Dynawo, else the last ones chosen.
  const [folder, setFolder] = useState(() => built ?? localStorage.getItem(FOLDER_KEY))
  const [description, setDescription] = useState('')
  // The plan, for `of`.
  const [shown, setShown] = useState<{ of: string; plan: SourcesPlan } | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [error, setError] = useState<{ of: string; message: string } | null>(null)
  const [writing, setWriting] = useState(false)
  const [written, setWritten] = useState<string[] | null>(null)
  // Lines proposed for the models that the user does not want.
  const [refused, setRefused] = useState<Set<string>>(new Set())

  const wanted = JSON.stringify({ ...JSON.parse(assembly), path: folder, description })
  useEffect(() => {
    if (!folder || written) return
    let dropped = false
    const timer = setTimeout(() => {
      client.post<SourcesPlan>(`${API}/plan`, JSON.parse(wanted))
        .then(res => {
          if (dropped) return
          setShown({ of: wanted, plan: res.data })
          localStorage.setItem(FOLDER_KEY, folder)
        })
        .catch(err => { if (!dropped) setError({ of: wanted, message: errorDetail(err, 'The sources could not be read') }) })
    }, 300)
    return () => { dropped = true; clearTimeout(timer) }
  }, [wanted, folder, attempt, written])

  const add = async (plan: SourcesPlan) => {
    setWriting(true)
    setError(null)
    try {
      const res = await client.post<{ written: string[] }>(`${API}/add`, {
        ...JSON.parse(wanted), token: plan.token, replace: plan.xml_state === 'different', fixes: chosenFixes(plan, refused),
      })
      setWritten(res.data.written)
    } catch (err) {
      setError({ of: wanted, message: errorDetail(err, 'The sources could not be written') })
      // Changed meanwhile: show the changes there are now.
      if (errorStatus(err) === 409) setAttempt(n => n + 1)
    } finally {
      setWriting(false)
    }
  }

  const failure = error?.of === wanted ? error.message : null
  const plan = shown?.of === wanted ? shown.plan : null
  const changes = plan !== null && changesSources(plan, refused)
  const todo = plan?.issues.filter(i => !i.fix) ?? []
  const fixes = plan?.issues.flatMap(i => (i.fix ? [{ message: i.message, fix: i.fix }] : [])) ?? []
  const replaces = plan?.xml_state === 'different'
  return (
    <Modal title={`Add ${name} to the Dynawo sources`} open width={860} onCancel={onClose} footer={written ? (
      <Button type="primary" onClick={onClose}>Close</Button>
    ) : [
      <Button key="cancel" onClick={onClose}>Cancel</Button>,
      <Button key="add" type="primary" danger={replaces} loading={writing} disabled={!plan || !changes}
        onClick={() => plan && add(plan)}>{replaces ? 'Replace in the sources' : 'Add to the sources'}</Button>,
    ]}>
      <Space orientation="vertical" style={{ width: '100%' }} size={12}>
        {written && (
          <Alert type="success" showIcon description={<>
            Written: <ul style={{ margin: '4px 0' }}>{written.map(f => <li key={f}><Text code>{f}</Text></li>)}</ul>
            Nothing is committed: check the changes with git.
          </>} />
        )}
        {!written && folder === null && (
          <>
            <Text type="secondary">
              Choose your Dynawo sources: the folder of a Dynawo git clone, or any folder in it. The model is
              added to its <Text code>dynawo/sources/Models/Modelica/PreassembledModels</Text>, to be built with
              Dynawo. Not a Modelica library (the <Text code>ddb</Text> folder or a copy of it), nor an
              installed Dynawo: they cannot build it.
            </Text>
            <DirectoryPicker onCancel={onClose} onSelect={setFolder} />
          </>
        )}
        {!written && folder !== null && (
          <>
            <Space wrap>
              <Text code>{plan?.modelica ?? folder}</Text>
              {plan?.version && <Text type="secondary">Dynawo {plan.version}</Text>}
              {plan && plan.modelica === built && <Tag color="blue">sources of the selected Dynawo</Tag>}
              <Button size="small" icon={<FolderOpenOutlined />} onClick={() => { setFolder(null); setError(null) }}>Other sources…</Button>
            </Space>
            {failure && <Alert type="error" showIcon description={failure} />}
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <Text style={{ whiteSpace: 'nowrap' }}>Description</Text>
              <Input size="small" placeholder="comment of the .xml (optional)" value={description} maxLength={200}
                aria-label="Description" onChange={e => setDescription(e.target.value)} />
            </div>
            {!plan && !failure && <Spin />}
            {todo.length > 0 && (
              <Alert type="warning" showIcon description={<>
                To do in the sources for the models it uses (not done here):
                <ul style={{ margin: '4px 0' }}>{todo.map(issue => <li key={issue.message}>{issue.message}</li>)}</ul>
              </>} />
            )}
            {plan && !changes && <Alert type="info" showIcon description="Already in the sources and in the CMakeLists: nothing to add." />}
            {plan && plan.xml_state !== 'same' && (
              <div>
                {replaces
                  ? <Alert type="warning" showIcon description={`Another ${name}.xml is in the sources: it is replaced.`} style={{ marginBottom: 8 }} />
                  : <Text>New file:</Text>}
                <Collapse size="small" items={[{
                  key: 'xml', label: <Text code>{plan.xml_path}</Text>,
                  children: <pre style={{ fontSize: 12, margin: 0, overflow: 'auto', maxHeight: 260 }}>{plan.xml}</pre>,
                }]} />
              </div>
            )}
            {plan && plan.cmake.length > 0 && (
              <div data-kind="cmake">
                <Text>Line added in</Text> <Text code>{plan.cmake_path}</Text>
                <Added lines={plan.cmake} />
              </div>
            )}
            {fixes.length > 0 && (
              <div data-kind="fixes">
                <Text>Missing for the models it uses:</Text>
                {fixes.map(({ message, fix }) => (
                  <div key={fix.id} style={{ marginTop: 8 }}>
                    <Checkbox checked={!refused.has(fix.id)} onChange={e => setRefused(prev => {
                      const next = new Set(prev)
                      if (e.target.checked) next.delete(fix.id)
                      else next.add(fix.id)
                      return next
                    })}>{message}: add it</Checkbox>
                    {!refused.has(fix.id) && <Added lines={fix.lines} />}
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </Space>
    </Modal>
  )
}
