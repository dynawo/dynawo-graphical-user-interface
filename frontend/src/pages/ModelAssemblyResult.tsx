//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, Button, Card, Collapse, Modal, Space, Steps, Tooltip, Typography } from 'antd'
import { BranchesOutlined, BuildOutlined, CopyOutlined, DownloadOutlined, FileTextOutlined, SaveOutlined, StopOutlined } from '@ant-design/icons'
import client from '../api/client'
import { errorDetail, errorStatus } from '../api/errors'
import ModelAssemblySources from './ModelAssemblySources'
import {
  failureHints, fewNames, STAGE_LABEL, type Built, type Compilation, type Draft, type PlacedIssue, type Usability,
} from './modelAssembly'

const { Text } = Typography

const API = '/model-assembly'
const POLL_MS = 1000

interface Props {
  draft: Draft
  built: { connects: Built[]; inits: Built[] } | null  // null while the proposals are not known
  issues: PlacedIssue[] | null  // null while not checked
  usability: Usability | null  // null while not known
  onRename: (renames: Record<string, string>) => void
  openInit: string[]
  fileProblem: string | null  // files of the models to write first
  compileProblems: string[]
  dynawoSources: string | null  // those of the selected Dynawo
  onSourcesClosed: () => void  // the sources may have been chosen
  onSaved: (name: string) => void
  onCompiled: () => void
}

function Progress({ compilation, onCancel }: { compilation: Compilation; onCancel: () => void }) {
  const running = compilation.state === 'running'
  return (
    <Space orientation="vertical" style={{ width: '100%' }} size={8}>
      <Steps size="small" current={compilation.stages.indexOf(compilation.stage)}
        status={compilation.state === 'failed' ? 'error' : compilation.state === 'succeeded' ? 'finish' : 'process'}
        items={compilation.stages.map(stage => ({ title: STAGE_LABEL[stage] ?? stage }))} />
      <Space>
        <Text type="secondary">{compilation.name}: {compilation.elapsed.toFixed(0)} s</Text>
        {running && <Button size="small" icon={<StopOutlined />} onClick={onCancel}>Cancel</Button>}
      </Space>
    </Space>
  )
}

function Outcome({ compilation, openInit }: { compilation: Compilation; openInit: string[] }) {
  const log = (
    <Button size="small" icon={<FileTextOutlined />} href="/api/model-assembly/compile/log" target="_blank">Log</Button>
  )
  if (compilation.state === 'cancelled') return <Alert type="info" showIcon description="Compilation cancelled: nothing was added." />
  if (compilation.state === 'succeeded') {
    return (
      <Alert type="success" showIcon action={log} description={<>
        <Text strong>{compilation.name}</Text> is compiled and added to <Text code>{compilation.dynawo}</Text>. A .dyd uses it
        with <Text code>lib="{compilation.name}"</Text>.
        {compilation.message && <><br /><Text type="warning">{compilation.message}</Text></>}
      </>} />
    )
  }
  return (
    <Alert type="error" showIcon action={log} description={<>
      {compilation.message} <Text type="secondary">({STAGE_LABEL[compilation.stage] ?? compilation.stage})</Text>
      <ul style={{ margin: '4px 0' }}>
        {compilation.errors.map((e, i) => (
          <li key={i}>{e.file && <Text code>{e.file}{e.line ? `:${e.line}` : ''}</Text>} {e.message}</li>
        ))}
      </ul>
      {failureHints(compilation, openInit).map(hint => <div key={hint}><Text strong>{hint}</Text></div>)}
      Nothing was added to the Dynawo.
    </>} />
  )
}

function PowsyblUse({ usability, onRename }: { usability: Usability; onRename: (renames: Record<string, string>) => void }) {
  const { categories, renames, closest, missing } = usability
  const ids = Object.entries(renames)
  if (categories.length > 0) {
    return <Alert type="info" showIcon description={`Dynamic Association will be able to use it, as ${categories.join(', ')}.`} />
  }
  return (
    <Alert type={ids.length > 0 || closest ? 'warning' : 'info'} showIcon
      action={ids.length > 0 && <Button size="small" onClick={() => onRename(renames)}>Rename</Button>}
      description={<>
        Dynamic Association will not be able to use it:{' '}
        {ids.length > 0 ? `PowSyBl needs the id ${ids.map(([from, to]) => `"${to}" for "${from}"`).join(', ')}.`
          : closest ? `for the category ${closest}, PowSyBl also needs ${fewNames(missing)}.`
            : 'it has the variables of no category of PowSyBl.'}
        {' '}It can still be used in a .dyd written by hand.
      </>} />
  )
}

/** Preview, save and compilation of the assembly. */
export default function ModelAssemblyResult({
  draft, built, issues, usability, onRename, openInit, fileProblem, compileProblems, dynawoSources, onSourcesClosed, onSaved, onCompiled,
}: Props) {
  const [compilation, setCompilation] = useState<Compilation | null>(null)
  const [starting, setStarting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [replacing, setReplacing] = useState<{ action: 'save' | 'compile'; reason: string } | null>(null)
  const [preview, setPreview] = useState<{ of: string; xml: string | null; error: string | null } | null>(null)
  const [showPreview, setShowPreview] = useState(false)
  const [sources, setSources] = useState(false)
  const compiled = useRef(onCompiled)
  useEffect(() => { compiled.current = onCompiled })

  const body = built && {
    name: draft.name, units: draft.units,
    connects: built.connects.map(b => b.connection), init_connects: built.inits.map(b => b.connection),
  }
  const wanted = JSON.stringify(body)
  const errors = issues?.filter(i => i.level === 'error') ?? []
  const running = compilation?.state === 'running'

  // ── Preview ────────────────────────────────────────────────────────────────

  const previewed = showPreview && body !== null && draft.units.length > 0
  useEffect(() => {
    if (!previewed) return
    let dropped = false
    const timer = setTimeout(() => {
      client.post<string>(`${API}/xml`, JSON.parse(wanted))
        .then(res => { if (!dropped) setPreview({ of: wanted, xml: res.data, error: null }) })
        .catch(err => {
          if (dropped) return
          setPreview({ of: wanted, xml: null, error: errorDetail(err, 'The assembly has errors') })
        })
    }, 250)
    return () => { dropped = true; clearTimeout(timer) }
  }, [previewed, wanted])

  const download = (xml: string) => {
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([xml], { type: 'application/xml' }))
    link.download = `${draft.name}.xml`
    link.click()
    URL.revokeObjectURL(link.href)
  }

  // ── Compilation ────────────────────────────────────────────────────────────

  useEffect(() => {
    let dropped = false
    client.get<Compilation | null>(`${API}/compile`).then(res => { if (!dropped) setCompilation(res.data) }).catch(() => undefined)
    return () => { dropped = true }
  }, [])
  useEffect(() => {
    if (!running) return
    let dropped = false
    const timer = setInterval(() => {
      client.get<Compilation | null>(`${API}/compile`)
        .then(res => {
          if (dropped) return
          setCompilation(res.data)
          if (res.data?.state === 'succeeded') compiled.current()
        })
        .catch(() => undefined)  // asked again
    }, POLL_MS)
    return () => { dropped = true; clearInterval(timer) }
  }, [running])

  const cancel = () => {
    client.post<Compilation>(`${API}/compile/cancel`)
      .then(res => setCompilation(res.data))
      .catch(err => setError(errorDetail(err, 'The compilation could not be cancelled')))
  }

  const send = useCallback(async (action: 'save' | 'compile', replace: boolean) => {
    const busy = action === 'save' ? setSaving : setStarting
    busy(true)
    setError(null)
    setNotice(null)
    setReplacing(null)
    try {
      const sent = { ...JSON.parse(wanted), draft, replace }
      if (action === 'save') {
        const res = await client.post<{ name: string; folder: string }>(`${API}/save`, sent)
        setNotice(`Saved in ${res.data.folder}`)
      } else {
        const res = await client.post<Compilation>(`${API}/compile`, sent)
        setCompilation(res.data)
      }
      onSaved(draft.name)
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: { code?: string } } } }).response?.data?.detail
      if (errorStatus(err) === 409 && detail?.code === 'exists') {
        setReplacing({ action, reason: errorDetail(err, 'A model of that name exists') })
      } else {
        setError(errorDetail(err, action === 'save' ? 'The assembly could not be saved' : 'The compilation could not start'))
      }
    } finally {
      busy(false)
    }
  }, [wanted, draft, onSaved])

  const empty = draft.units.length === 0
  const notReady = empty ? 'Add models first' : !body || !issues ? 'Being checked' : errors.length > 0 ? 'The assembly has errors' : null
  const cannotCompile = compileProblems.length > 0 ? compileProblems.join('; ') : notReady ?? fileProblem

  return (
    <Card title="Result" size="small" style={{ marginBottom: 16 }} data-kind="result">
      <Space orientation="vertical" style={{ width: '100%' }} size={12}>
        {!empty && errors.length > 0 && (
          <Alert type="error" showIcon description={`${errors.length} error${errors.length === 1 ? '' : 's'} to fix: ${errors[0].message}`} />
        )}
        {!empty && openInit.length > 0 && (
          <Alert type="warning" showIcon description={`Inputs of the INIT models not connected: ${fewNames(openInit, 8)}. The model will probably not compile.`} />
        )}
        {fileProblem && !empty && (
          <Alert type="error" showIcon description={`Cannot be compiled before the files of the models are written: ${fileProblem}.`} />
        )}
        {usability && !empty && <PowsyblUse usability={usability} onRename={onRename} />}
        <Space wrap>
          <Tooltip title="Keeps the assembly, even unfinished, out of the Dynawo">
            <Button icon={<SaveOutlined />} loading={saving} disabled={empty || !body || running} onClick={() => send('save', false)}>Save</Button>
          </Tooltip>
          <Tooltip title={cannotCompile}>
            <Button type="primary" icon={<BuildOutlined />} loading={starting || running} disabled={cannotCompile !== null}
              onClick={() => send('compile', false)}>
              Compile
            </Button>
          </Tooltip>
          <Tooltip title={notReady ?? 'Adds the .xml, and its line in the CMakeLists, to a Dynawo source tree'}>
            <Button icon={<BranchesOutlined />} disabled={notReady !== null} onClick={() => setSources(true)}>Add to the Dynawo sources…</Button>
          </Tooltip>
          <Text type="secondary">
            Compiling saves the assembly and takes a short while: 20 s to 1 minute for a generator with its controllers, more for bigger models.
          </Text>
        </Space>
        {error && <Alert type="error" showIcon closable={{ onClose: () => setError(null) }} description={error} />}
        {notice && <Alert type="success" showIcon closable={{ onClose: () => setNotice(null) }} description={notice} />}
        {compilation && <Progress compilation={compilation} onCancel={cancel} />}
        {compilation && !running && <Outcome compilation={compilation} openInit={openInit} />}
        <Collapse size="small" activeKey={showPreview ? ['xml'] : []} onChange={keys => setShowPreview(keys.length > 0)} items={[{
          key: 'xml',
          label: 'Preview of the .xml',
          children: empty ? <Text type="secondary">Add models first</Text>
            : preview?.of !== wanted ? <Text type="secondary">Being written…</Text>
              : preview.xml === null ? <Text type="danger">{preview.error}</Text> : (
                <Space orientation="vertical" style={{ width: '100%' }}>
                  <Space>
                    <Button size="small" icon={<CopyOutlined />} onClick={() => { navigator.clipboard?.writeText(preview.xml!) }}>Copy</Button>
                    <Button size="small" icon={<DownloadOutlined />} onClick={() => download(preview.xml!)}>Download</Button>
                  </Space>
                  <pre style={{ fontSize: 12, margin: 0, overflowX: 'auto' }}>{preview.xml}</pre>
                </Space>
              ),
        }]} />
      </Space>
      {sources && body && <ModelAssemblySources assembly={wanted} name={draft.name} built={dynawoSources}
        onClose={() => { setSources(false); onSourcesClosed() }} />}
      <Modal title="Replace the model?" open={replacing !== null} okText="Replace" okButtonProps={{ danger: true }}
        onOk={() => replacing && send(replacing.action, true)} onCancel={() => setReplacing(null)}>
        {replacing?.reason}. {replacing?.action === 'save'
          ? 'Saving replaces it, with the sources kept from its compilations.'
          : 'The saved model and its sources are replaced at once, the compiled one if the compilation succeeds.'}
      </Modal>
    </Card>
  )
}
