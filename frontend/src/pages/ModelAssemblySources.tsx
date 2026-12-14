//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Checkbox, Collapse, Input, Modal, Radio, Select, Space, Spin, Tag, Typography, theme } from 'antd'
import { FolderOpenOutlined, SafetyCertificateOutlined } from '@ant-design/icons'
import DirectoryPicker from './DirectoryPicker'
import client from '../api/client'
import { errorDetail, errorStatus } from '../api/errors'
import { changesSources, chosenCopies, chosenFixes, gitCommands, onHost, type SourceCopy, type SourceLine, type SourcesPlan } from './modelAssembly'

const { Paragraph, Text } = Typography

const API = '/model-assembly/sources'

// Why a file of a library model is proposed.
const REASON: Record<SourceCopy['reason'], { label: string; color: string }> = {
  own: { label: 'your model', color: 'blue' },
  page: { label: 'changed on this page', color: 'green' },
  missing: { label: 'not in the sources', color: 'blue' },
  differs: { label: 'differs from the sources: another version of Dynawo, or changed by hand', color: 'warning' },
}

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

/** Adds the assembly to a Dynawo source tree, with its own models: shows the changes, checks them, then makes them. */
export default function ModelAssemblySources({ assembly, name, built, onClose }: Props) {
  // Starts with the sources of the selected Dynawo, else the last ones chosen.
  const [folder, setFolder] = useState(() => built ?? localStorage.getItem(FOLDER_KEY))
  const [description, setDescription] = useState('')
  // Chosen here: remembered for the selected Dynawo.
  const [picked, setPicked] = useState(false)
  // Packages chosen for own models, by name.
  const [packages, setPackages] = useState<Record<string, string>>({})
  // The plan, for `of`.
  const [shown, setShown] = useState<{ of: string; plan: SourcesPlan } | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [error, setError] = useState<{ of: string; message: string } | null>(null)
  const [writing, setWriting] = useState(false)
  const [written, setWritten] = useState<{ files: string[]; repository: string | null; host: string | null } | null>(null)
  // Lines and copies proposed that the user does not want.
  const [refused, setRefused] = useState<Set<string>>(new Set())
  // Copies already shown, with their name: those not proposed start refused.
  const seen = useRef(new Set<string>())
  const [checking, setChecking] = useState(false)
  const [checked, setChecked] = useState<{ of: string; problems: string[] } | null>(null)
  // Of the Dynawo issue, for the git commands.
  const [issue, setIssue] = useState('')
  // GitHub login whose fork is pushed to; null: pushed to dynawo/dynawo.
  const [fork, setFork] = useState<string | null>(null)

  const wanted = JSON.stringify({ ...JSON.parse(assembly), path: folder, description, packages, remember: picked })
  useEffect(() => {
    if (!folder || written) return
    let dropped = false
    const timer = setTimeout(() => {
      client.post<SourcesPlan>(`${API}/plan`, JSON.parse(wanted))
        .then(res => {
          if (dropped) return
          setShown({ of: wanted, plan: res.data })
          setRefused(prev => {
            const next = new Set(prev)
            for (const copy of res.data.copies) {
              const key = `${copy.id}:${copy.name}`
              if (!seen.current.has(key) && !copy.proposed) next.add(copy.id)
              seen.current.add(key)
            }
            return next
          })
          localStorage.setItem(FOLDER_KEY, folder)
        })
        .catch(err => { if (!dropped) setError({ of: wanted, message: errorDetail(err, 'The sources could not be read') }) })
    }, 300)
    return () => { dropped = true; clearTimeout(timer) }
  }, [wanted, folder, attempt, written])

  const failure = error?.of === wanted ? error.message : null
  const plan = shown?.of === wanted ? shown.plan : null
  const choice = plan && { ...JSON.parse(wanted), fixes: chosenFixes(plan, refused), copies: chosenCopies(plan, refused) }
  const choiceKey = JSON.stringify(choice)

  const add = async (plan: SourcesPlan) => {
    setWriting(true)
    setError(null)
    try {
      const res = await client.post<{ written: string[] }>(`${API}/add`, {
        ...choice, token: plan.token, replace: plan.xml_state === 'different',
      })
      setWritten({ files: res.data.written, repository: plan.repository, host: plan.repository_host })
    } catch (err) {
      setError({ of: wanted, message: errorDetail(err, 'The sources could not be written') })
      // Changed meanwhile: show the changes there are now.
      if (errorStatus(err) === 409) setAttempt(n => n + 1)
    } finally {
      setWriting(false)
    }
  }

  const check = async () => {
    setChecking(true)
    try {
      const res = await client.post<{ problems: string[] }>(`${API}/check`, choice)
      setChecked({ of: choiceKey, problems: res.data.problems })
    } catch (err) {
      setChecked({ of: choiceKey, problems: [errorDetail(err, 'The sources could not be checked')] })
    } finally {
      setChecking(false)
    }
  }

  const toggle = (id: string, on: boolean) => setRefused(prev => {
    const next = new Set(prev)
    if (on) next.delete(id)
    else next.add(id)
    return next
  })

  const changes = plan !== null && changesSources(plan, refused)
  const copies = new Set(plan ? chosenCopies(plan, refused) : [])
  const todo = plan?.issues.filter(i => !i.fix) ?? []
  const fixes = plan?.issues.flatMap(i => (i.fix && (!i.fix.needs || copies.has(i.fix.needs))
    ? [{ message: i.message, fix: i.fix }] : [])) ?? []
  const unplaced = plan?.copies.filter(c => c.name === null).map(c => c.model) ?? []
  const replaces = plan?.xml_state === 'different'
  const result = checked?.of === choiceKey ? checked.problems : null
  const own = plan?.copies.filter(c => c.reason === 'own') ?? []
  const library = plan?.copies.filter(c => c.reason !== 'own') ?? []
  const files = (copy: SourceCopy) => copies.has(copy.id) && (
    <Collapse size="small" style={{ marginTop: 4 }} items={copy.files.filter(f => f.state !== 'same').map(f => ({
      key: f.target,
      label: <><Text code>{f.target}</Text> <Text type="secondary">{f.state === 'new' ? 'new' : 'changed'}</Text></>,
      children: <pre style={{ fontSize: 12, margin: 0, overflow: 'auto', maxHeight: 260 }}>{f.diff || f.content}</pre>,
    }))} />
  )
  const commands = written?.repository
    ? gitCommands(written.repository, written.files, name, issue.trim(), fork?.trim() ?? null, written.host ?? written.repository)
    : null
  // The files written, as the host sees them when the GUI runs in Docker.
  const shownFile = (file: string) => (written?.repository && written.host ? onHost(file, written.repository, written.host) : file)
  return (
    <Modal title={`Add ${name} to the Dynawo sources`} open width={860} onCancel={onClose} footer={written ? (
      <Button type="primary" onClick={onClose}>Close</Button>
    ) : [
      <Button key="cancel" onClick={onClose}>Cancel</Button>,
      <Button key="add" type="primary" danger={replaces} loading={writing} disabled={!plan || !changes || unplaced.length > 0}
        onClick={() => plan && add(plan)}>{replaces ? 'Replace in the sources' : 'Add to the sources'}</Button>,
    ]}>
      <Space orientation="vertical" style={{ width: '100%' }} size={12}>
        {written && (
          <Alert type="success" showIcon description={<>
            Written: <ul style={{ margin: '4px 0' }}>{written.files.map(f => <li key={f}><Text code>{shownFile(f)}</Text></li>)}</ul>
            Nothing is committed: check the changes with git.
          </>} />
        )}
        {commands && (
          <div data-kind="git">
            <Text>
              To propose it to Dynawo: open an issue on{' '}
              <a href="https://github.com/dynawo/dynawo/issues" target="_blank" rel="noreferrer">github.com/dynawo/dynawo</a>{' '}
              first (Dynawo asks for one), then run in a terminal the commands below: the branch starts with the issue
              number. Then open the pull request on GitHub, towards the master branch of dynawo/dynawo.
            </Text>
            <div style={{ margin: '8px 0 0' }}>
              <Radio.Group size="small" value={fork === null ? 'origin' : 'fork'}
                onChange={e => setFork(e.target.value === 'fork' ? '' : null)} options={[
                  { value: 'origin', label: 'Push to dynawo/dynawo (you can write to it)' },
                  { value: 'fork', label: 'Push to my fork' },
                ]} />
            </div>
            {fork !== null && (
              <div style={{ margin: '4px 0 0' }}>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  Without write access to dynawo/dynawo: fork it on GitHub (Fork button), then push the branch to your
                  fork. Skip <Text code style={{ fontSize: 12 }}>git remote add</Text> if the clone already knows it.
                </Text>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 4 }}>
                  <Text style={{ whiteSpace: 'nowrap' }}>GitHub login</Text>
                  <Input size="small" style={{ width: 200 }} value={fork} aria-label="GitHub login"
                    status={fork.trim() && !/^[\w-]+$/.test(fork.trim()) ? 'error' : undefined}
                    onChange={e => setFork(e.target.value)} />
                </div>
              </div>
            )}
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, margin: '8px 0 4px' }}>
              <Text style={{ whiteSpace: 'nowrap' }}>Issue number</Text>
              <Input size="small" style={{ width: 120 }} placeholder="e.g. 4321" value={issue} aria-label="Issue number"
                status={issue.trim() && !/^\d+$/.test(issue.trim()) ? 'error' : undefined}
                onChange={e => setIssue(e.target.value.replace(/^#/, ''))} />
            </div>
            <Paragraph copyable={{ text: commands }} style={{ marginBottom: 0 }}>
              <pre style={{ fontSize: 12, margin: '4px 0 0' }}>{commands}</pre>
            </Paragraph>
          </div>
        )}
        {!written && folder === null && (
          <>
            <Text type="secondary">
              Choose your Dynawo sources: the folder of a Dynawo git clone, or any folder in it. The model is
              added to its <Text code>dynawo/sources/Models/Modelica/PreassembledModels</Text>, to be built with
              Dynawo. Not a Modelica library (the <Text code>ddb</Text> folder or a copy of it), nor an
              installed Dynawo: they cannot build it. The clone does not need to be built.
            </Text>
            <DirectoryPicker onCancel={onClose} onSelect={path => { setFolder(path); setPicked(true) }} />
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
            {plan?.version && plan.dynawo_version && plan.version !== plan.dynawo_version && (
              <Alert type="warning" showIcon description={`These sources are Dynawo ${plan.version}, the selected Dynawo is ${
                plan.dynawo_version}: the models read on this page may not be those of the sources.`} />
            )}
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
            {unplaced.length > 0 && (
              <Alert type="warning" showIcon description={`Choose the package of ${unplaced.join(', ')} in the Dynawo library.`} />
            )}
            {plan && !changes && <Alert type="info" showIcon description="Already in the sources and in the CMakeLists: nothing to add." />}
            {plan && own.length > 0 && (
              <div data-kind="copies">
                <Text>Models of your own, copied into the sources:</Text>
                {own.map(copy => (
                  <div key={copy.id} style={{ marginTop: 8 }}>
                    <Checkbox checked={copies.has(copy.id)} disabled={copy.name === null}
                      onChange={e => toggle(copy.id, e.target.checked)}>
                      {copy.model}
                      {copy.name && copy.name !== copy.model && <> as <Text code>{copy.name}</Text></>}
                      {copy.state === 'different' && <Tag color="warning" style={{ marginLeft: 8 }}>replaces the one in the sources</Tag>}
                    </Checkbox>
                    {!copy.model.startsWith('Dynawo.') && (
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, margin: '4px 0 0 24px' }}>
                        <Text type="secondary" style={{ whiteSpace: 'nowrap' }}>Package</Text>
                        <Select size="small" showSearch style={{ flex: 1 }} aria-label={`Package of ${copy.model}`}
                          placeholder="a package of the Dynawo library" value={copy.package ?? undefined}
                          options={plan.packages.map(p => ({ value: p, label: p }))}
                          onChange={p => setPackages(prev => ({ ...prev, [copy.model]: p }))} />
                      </div>
                    )}
                    {files(copy)}
                  </div>
                ))}
              </div>
            )}
            {plan && library.length > 0 && (
              <div data-kind="library">
                <Text>Files of library models that are not those of the sources:</Text>
                {library.map(copy => (
                  <div key={copy.id} style={{ marginTop: 8 }}>
                    <Checkbox checked={copies.has(copy.id)} onChange={e => toggle(copy.id, e.target.checked)}>
                      <Text code>{copy.files[0]?.target.split('/').pop()}</Text> of {copy.model}
                      <Tag color={REASON[copy.reason].color} style={{ marginLeft: 8 }}>{REASON[copy.reason].label}</Tag>
                    </Checkbox>
                    {files(copy)}
                  </div>
                ))}
              </div>
            )}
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
                    <Checkbox checked={!refused.has(fix.id)} onChange={e => toggle(fix.id, e.target.checked)}>{message}: add it</Checkbox>
                    {!refused.has(fix.id) && <Added lines={fix.lines} />}
                  </div>
                ))}
              </div>
            )}
            {plan && changes && unplaced.length === 0 && (
              <div data-kind="check">
                <Space wrap>
                  <Button size="small" icon={<SafetyCertificateOutlined />} loading={checking} onClick={check}>Check in the sources</Button>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    Reads the assembly with the sources as they would be, without writing them.
                  </Text>
                </Space>
                {result && (result.length === 0
                  ? <Alert type="success" showIcon style={{ marginTop: 8 }}
                    description="No problem: the models of the assembly are read and instantiated with the sources as they would be." />
                  : <Alert type="error" showIcon style={{ marginTop: 8 }} description={<>
                    With the sources as they would be:
                    <ul style={{ margin: '4px 0' }}>{result.map(p => <li key={p}>{p}</li>)}</ul>
                  </>} />)}
              </div>
            )}
          </>
        )}
      </Space>
    </Modal>
  )
}
