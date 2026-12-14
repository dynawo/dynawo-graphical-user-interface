//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Alert, Button, Card, Col, Empty, Input, Popconfirm, Row as GridRow, Select, Space, Spin, Tag, Tooltip, Typography } from 'antd'
import { ClearOutlined, DeleteOutlined, FileAddOutlined } from '@ant-design/icons'
import client from '../api/client'
import { errorDetail, retryTransient } from '../api/errors'
import ModelAssemblyConnections from './ModelAssemblyConnections'
import ModelAssemblyFiles from './ModelAssemblyFiles'
import ModelAssemblyOpenXml from './ModelAssemblyOpenXml'
import ModelAssemblyParameters from './ModelAssemblyParameters'
import ModelAssemblyResult from './ModelAssemblyResult'
import ModelAssemblySaved from './ModelAssemblySaved'
import { FolderBar, ModelBrowser } from './ModelAssemblyModels'
import {
  buildConnections, connectedPorts, fileNeeds, needText, openInitInputs, placeIssues, proposedInit, removeUnit, renameUnit, renameUnits, shortName, EMPTY_DRAFT, IDENTIFIER,
  type Availability, type Draft, type DynawoSources, type FolderInfo, type InitCandidate, type Issue, type ModelInfo, type ModelsResponse,
  type FileKind, type FileNeed, type FileStates, type PlacedIssue, type Suggestions, type Unit, type Usability,
} from './modelAssembly'

const { Text, Title } = Typography

const API = '/model-assembly'
const NO_SUGGESTIONS: Suggestions = { connect: [], init_connect: [], unreadable: [] }

// What the proposals of an assembly depend on.
const signature = (units: Unit[]) => JSON.stringify(units)

interface UnitLineProps {
  unit: Unit
  others: string[]  // ids of the other units
  candidates: InitCandidate[] | undefined
  onId: (id: string) => void
  onInit: (init: string | null) => void
  onOpenInit: () => void
  onRemove: () => void
  needs: FileNeed[]  // files of its model and INIT model to write
  onNeed: (need: FileNeed) => void
}

function UnitLine({ unit, others, candidates, onId, onInit, onOpenInit, onRemove, needs, onNeed }: UnitLineProps) {
  const [id, setId] = useState(unit.id)
  const problem = !IDENTIFIER.test(id) ? 'Letters, digits and _ only, starting with a letter'
    : others.includes(id) ? 'Already used' : null
  const options = (candidates ?? (unit.init ? [{ name: unit.init, computed: null, needed: 0, inputs: null }] : [])).map(c => ({
    value: c.name,
    label: shortName(c.name),
    title: c.name,
    help: [
      c.computed !== null && c.needed > 0 ? `computes ${c.computed} of the ${c.needed} parameters without value` : '',
      c.inputs ? `${c.inputs} input${c.inputs === 1 ? '' : 's'} to connect` : '',
    ].filter(Boolean).join(', '),
  }))
  return (
    <tr data-unit={unit.id}>
      <td style={{ padding: '4px 12px 4px 0', verticalAlign: 'top' }}>
        <Tooltip title={problem}>
          <Input size="small" style={{ width: 200 }} value={id} status={problem ? 'error' : undefined} aria-label={`Id of ${unit.model}`}
            onChange={e => setId(e.target.value)}
            onBlur={() => (problem ? setId(unit.id) : id !== unit.id && onId(id))}
            onPressEnter={e => e.currentTarget.blur()} />
        </Tooltip>
      </td>
      <td style={{ padding: '4px 12px 4px 0', verticalAlign: 'top' }}>
        <Space size={6}>
          <Tooltip title={unit.model}><Text style={{ lineHeight: '24px' }}>{shortName(unit.model)}</Text></Tooltip>
          {needs.length > 0 && (
            <Tooltip title={<>{needs.map(n => <div key={`${n.name} ${n.kind}`}>{needText(n)}: {n.reason}</div>)}Click to write it.</>}>
              <Tag color="red" style={{ cursor: 'pointer', marginInlineEnd: 0 }} onClick={() => onNeed(needs[0])}>
                {needs.some(n => n.missing) ? 'file missing' : 'file to update'}
              </Tag>
            </Tooltip>
          )}
        </Space>
      </td>
      <td style={{ padding: '4px 12px 4px 0', verticalAlign: 'top' }}>
        <Select size="small" style={{ width: 300 }} allowClear showSearch placeholder="no INIT model" value={unit.init ?? undefined}
          popupMatchSelectWidth={false} options={options}
          optionRender={o => (
            <Space>
              {o.data.label}
              {o.data.help && <Text type="secondary" style={{ fontSize: 12 }}>{o.data.help}</Text>}
            </Space>
          )}
          notFoundContent={candidates ? undefined : <Spin size="small" />}
          onOpenChange={open => { if (open) onOpenInit() }}
          onChange={v => onInit(v ?? null)} />
      </td>
      <td style={{ padding: '4px 0', verticalAlign: 'top' }}>
        <Button size="small" type="text" icon={<DeleteOutlined />} aria-label={`Remove ${unit.id}`} onClick={onRemove} />
      </td>
    </tr>
  )
}

export default function ModelAssembly() {
  const navigate = useNavigate()
  const [availability, setAvailability] = useState<Availability | null>(null)
  const [library, setLibrary] = useState<ModelsResponse | null>(null)
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT)
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [candidates, setCandidates] = useState<Record<string, InitCandidate[]>>({})
  const [infos, setInfos] = useState<Record<string, ModelInfo>>({})
  // Proposals, for the units of `of`.
  const [suggested, setSuggested] = useState<{ of: string; data: Suggestions }>({ of: signature([]), data: NO_SUGGESTIONS })
  const [checked, setChecked] = useState<{ of: string; issues: PlacedIssue[]; usability: Usability | null }>(
    { of: signature([]), issues: [], usability: null })
  // Number of readings of the folder and of its files: what was asked before is asked again.
  const [reading, setReading] = useState(0)
  const [copying, setCopying] = useState(false)
  // Number of saves and compilations: the list of saved models is asked again.
  const [saves, setSaves] = useState(0)
  const [note, setNote] = useState<string | null>(null)
  const [openingXml, setOpeningXml] = useState(false)
  const [lastXml, setLastXml] = useState<string | null>(null)
  // Files of the models: their states, whether the section is open (null: when there is one to write), the one shown.
  const [files, setFiles] = useState<{ list: FileStates[]; error: string | null }>({ list: [], error: null })
  const [filesOpen, setFilesOpen] = useState<boolean | null>(null)
  const [openedFile, setOpenedFile] = useState<{ name: string; kind: FileKind } | null>(null)

  const latest = useRef(draft)
  const pendingDraft = useRef<Draft | null>(null)
  const update = useCallback((change: (d: Draft) => Draft) => {
    latest.current = change(latest.current)
    setDraft(latest.current)
  }, [])

  // ── Loading ────────────────────────────────────────────────────────────────

  // The Dynawo sources, after they were chosen or forgotten.
  const showSources = (sources: DynawoSources | null) => setAvailability(prev => prev && { ...prev, sources })
  const reloadSources = () => {
    client.get<Availability>(`${API}/availability`).then(res => showSources(res.data.sources)).catch(() => undefined)
  }

  useEffect(() => {
    Promise.all([
      retryTransient(() => client.get<Availability>(`${API}/availability`)),
      retryTransient(() => client.get<Draft | null>(`${API}/draft`)),
    ])
      .then(([available, saved]) => {
        setAvailability(available.data)
        if (saved.data) update(() => saved.data!)
        setLoaded(true)
        if (available.data.can_read) {
          return client.get<ModelsResponse>(`${API}/models`).then(res => setLibrary(res.data))
        }
      })
      .catch(err => setError(errorDetail(err, 'Could not load the page')))
  }, [update])

  const read = async (request: () => Promise<{ data: FolderInfo }>) => {
    setBusy(true)
    setError(null)
    setNote(null)
    try {
      await request()
      const res = await client.get<ModelsResponse>(`${API}/models`)
      setLibrary(res.data)
      setCandidates({})
      setInfos({})
      setReading(n => n + 1)
    } catch (err) {
      setError(errorDetail(err, 'The folder could not be read'))
    } finally {
      setBusy(false)
    }
  }

  const openSaved = (name: string) => read(async () => {
    const res = await client.post<FolderInfo & { draft: Draft; note: string | null }>(`${API}/saved/${name}/open`)
    update(() => res.data.draft)
    setNote(res.data.note)
    return res
  })

  // ── Saving the draft ───────────────────────────────────────────────────────

  const sendDraft = useCallback(() => {
    if (pendingDraft.current) client.put(`${API}/draft`, pendingDraft.current).catch(() => undefined)
    pendingDraft.current = null
  }, [])
  useEffect(() => {
    if (!loaded) return
    pendingDraft.current = draft
    const timer = setTimeout(sendDraft, 400)
    return () => clearTimeout(timer)
  }, [draft, loaded, sendDraft])
  // Sent at once when leaving the page.
  useEffect(() => sendDraft, [sendDraft])

  // ── Proposals and checks ───────────────────────────────────────────────────

  const units = draft.units
  const wanted = signature(units)
  const current = suggested.of === wanted
  useEffect(() => {
    if (!library || wanted === signature([])) return
    let dropped = false
    client.post<Suggestions>(`${API}/suggestions`, { units: JSON.parse(wanted) })
      .then(res => { if (!dropped) setSuggested({ of: wanted, data: res.data }) })
      .catch(err => { if (!dropped) setError(errorDetail(err, 'Could not read the models')) })
    return () => { dropped = true }
  }, [wanted, library, reading])

  useEffect(() => {
    if (!library || !current || units.length === 0) return
    let dropped = false
    const timer = setTimeout(() => {
      const connects = buildConnections(suggested.data.connect, draft.choices, draft.manual)
      const inits = buildConnections(suggested.data.init_connect, draft.init_choices, draft.init_manual)
      client.post<{ issues: Issue[]; usability: Usability | null }>(`${API}/check`, {
        name: draft.name, units, connects: connects.map(b => b.connection), init_connects: inits.map(b => b.connection),
      })
        .then(res => {
          if (dropped) return
          setChecked({ of: wanted, issues: placeIssues(res.data.issues, connects, inits), usability: res.data.usability })
        })
        .catch(err => { if (!dropped) setError(errorDetail(err, 'Could not check the assembly')) })
    }, 250)
    return () => { dropped = true; clearTimeout(timer) }
  }, [draft, units, suggested, current, wanted, library])

  useEffect(() => {
    if (!library || units.length === 0) return
    let dropped = false
    client.post<{ files: FileStates[] }>(`${API}/files`, { units: JSON.parse(wanted) })
      .then(res => { if (!dropped) setFiles({ list: res.data.files, error: null }) })
      .catch(err => { if (!dropped) setFiles({ list: [], error: errorDetail(err, 'Could not read the files of the models') }) })
    return () => { dropped = true }
  }, [wanted, library, reading, units.length])

  // Connectors of the models used, for the connections added by hand.
  const names = useMemo(() => [...new Set(units.flatMap(u => (u.init ? [u.model, u.init] : [u.model])))], [units])
  useEffect(() => {
    if (!library) return
    let dropped = false
    for (const name of names.filter(n => !infos[n])) {
      client.get<ModelInfo>(`${API}/model`, { params: { name } })
        .then(res => { if (!dropped) setInfos(prev => ({ ...prev, [name]: res.data })) })
        .catch(() => undefined)  // given by the check
    }
    return () => { dropped = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [names, library, reading])

  // ── Units ──────────────────────────────────────────────────────────────────

  const loadCandidates = async (model: string): Promise<InitCandidate[]> => {
    if (candidates[model]) return candidates[model]
    const res = await client.get<{ candidates: InitCandidate[] }>(`${API}/init-candidates`, { params: { name: model } })
    setCandidates(prev => ({ ...prev, [model]: res.data.candidates }))
    return res.data.candidates
  }

  const adding = useRef(Promise.resolve())
  const addUnit = (model: string) => {
    // One after the other: each id depends on the previous ones.
    adding.current = adding.current.then(async () => {
      setError(null)
      try {
        const taken = latest.current.units.map(u => u.id)
        const [ids, inits] = await Promise.all([
          client.post<{ ids: string[] }>(`${API}/ids`, { models: [model], taken }),
          loadCandidates(model),
        ])
        const unit = { id: ids.data.ids[0], model, init: proposedInit(model, inits) }
        update(d => ({ ...d, units: [...d.units, unit] }))
      } catch (err) {
        setError(errorDetail(err, `${model} could not be added`))
      }
    })
  }

  // Null until the proposals are those of the units.
  const built = useMemo(() => (current ? {
    connects: buildConnections(suggested.data.connect, draft.choices, draft.manual),
    inits: buildConnections(suggested.data.init_connect, draft.init_choices, draft.init_manual),
  } : null), [current, suggested, draft.choices, draft.manual, draft.init_choices, draft.init_manual])
  const connected = useMemo(() => (built ? connectedPorts(built.connects) : null), [built])
  const modelsByUnit = useMemo(() => Object.fromEntries(
    units.flatMap(u => (infos[u.model] ? [[u.id, infos[u.model]]] : []))), [units, infos])
  const initsByUnit = useMemo(() => Object.fromEntries(
    units.flatMap(u => (u.init && infos[u.init] ? [[u.id, infos[u.init]]] : []))), [units, infos])

  const needs = useMemo(() => (connected ? fileNeeds(files.list, units, connected) : []), [connected, files, units])
  const showFiles = () => {
    setFilesOpen(true)
    setTimeout(() => document.getElementById('model-assembly-files')?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
  }
  const issues = checked.of === wanted ? checked.issues : []
  const general = issues.filter(i => i.kind === null)

  if (error && !loaded) return <Alert type="error" showIcon description={error} />
  return (
    <div style={{ maxWidth: 1400 }}>
      <Title level={3}>Model Assembly</Title>
      <Text type="secondary" style={{ display: 'block', marginBottom: 16 }}>
        Combine several Modelica models into one model, to be compiled with the selected Dynawo.
      </Text>

      {availability && !availability.can_read && (
        <Alert type="warning" showIcon style={{ marginBottom: 16 }} description={<>
          {availability.read_problems.join('; ')}. <a onClick={() => navigate('/dynawo-version')}>Dynawo Version</a>
        </>} />
      )}
      {availability?.can_read && !availability.can_compile && (
        <Alert type="warning" showIcon style={{ marginBottom: 16 }}
          description={`Models can be combined here but not compiled: ${availability.compile_problems.join('; ')}`} />
      )}
      {error && <Alert type="error" showIcon closable={{ onClose: () => setError(null) }} style={{ marginBottom: 16 }} description={error} />}

      {availability?.can_read && (
        <>
          {library && (
            <FolderBar folder={library} dynawoLibrary={availability.library_dir ?? ''} dynawoSources={availability.sources} busy={busy}
              onForgetSources={() => client.delete<{ sources: DynawoSources | null }>(`${API}/sources/remembered`)
                .then(res => showSources(res.data.sources)).catch(() => undefined)}
              copying={copying} onCopying={setCopying}
              onCopy={(parent, name) => read(() => client.post(`${API}/copy-library`, { parent, name }))}
              onReload={() => read(() => client.post(`${API}/reload`))}
              onFolder={folder => read(() => client.put(`${API}/folder`, { folder }))} />
          )}
          {openingXml && library && (
            <ModelAssemblyOpenXml replaces={units.length > 0} last={lastXml} onClose={() => setOpeningXml(false)}
              onOpened={(opened, leftOut, xml) => {
                setOpeningXml(false)
                setLastXml(xml)
                update(() => opened)
                setNote(leftOut.length > 0 ? `Not taken from the file: ${leftOut.join('; ')}` : null)
              }} />
          )}
          {note && <Alert type="warning" showIcon closable={{ onClose: () => setNote(null) }} style={{ marginBottom: 16 }} description={note} />}
          {library && (
            <ModelAssemblySaved version={saves} busy={busy} current={draft.saved} replaces={units.length > 0} onOpen={openSaved}
              onDeleted={name => {
                update(d => (d.saved === name ? { ...d, saved: null } : d))
                setReading(n => n + 1)
              }} />
          )}
          <GridRow gutter={16} style={{ marginBottom: 16 }}>
            <Col xs={24} xl={9}><ModelBrowser models={library?.models ?? []} loading={!library && !error} onAdd={addUnit} /></Col>
            <Col xs={24} xl={15}>
              <Card title="Assembly" size="small" style={{ height: '100%' }} extra={<Space>
                <Button size="small" icon={<FileAddOutlined />} disabled={!library || busy} onClick={() => setOpeningXml(true)}>Open an .xml…</Button>
                <Popconfirm title="Start a new assembly?" description="The models and connections below are removed." okText="Start again"
                  onConfirm={() => update(() => EMPTY_DRAFT)}>
                  <Button size="small" icon={<ClearOutlined />} disabled={units.length === 0}>New</Button>
                </Popconfirm>
              </Space>}>
                <Space orientation="vertical" style={{ width: '100%' }} size={12}>
                  <Space>
                    <Text>Name</Text>
                    <Input size="small" style={{ width: 300 }} value={draft.name} aria-label="Name of the assembly"
                      onChange={e => { const name = e.target.value; update(d => ({ ...d, name })) }} />
                  </Space>
                  {units.length === 0
                    ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Add models from the list" />
                    : (
                      <div style={{ overflowX: 'auto' }}>
                        <table>
                          <thead><tr style={{ textAlign: 'left' }}>
                            {['Id', 'Model', 'INIT model'].map(h => <th key={h}><Text type="secondary">{h}</Text></th>)}<th />
                          </tr></thead>
                          <tbody>
                            {units.map((unit, i) => (
                              <UnitLine key={`${i} ${unit.id}`} unit={unit} others={units.filter(u => u !== unit).map(u => u.id)}
                                candidates={candidates[unit.model]}
                                onId={id => update(d => renameUnit(d, unit.id, id))}
                                onInit={init => update(d => ({ ...d, units: d.units.map(u => (u.id === unit.id ? { ...u, init } : u)) }))}
                                onOpenInit={() => { loadCandidates(unit.model).catch(() => undefined) }}
                                onRemove={() => update(d => removeUnit(d, unit.id))}
                                needs={needs.filter(n => n.name === unit.model || n.name === unit.init)}
                                onNeed={need => setOpenedFile({ name: need.name, kind: need.kind })} />
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  {units.length > 0 && needs.length > 0 && (
                    <Alert type="error" showIcon action={<Button size="small" onClick={showFiles}>Show</Button>}
                      description={<>Files of the models to write: {needs.map(needText).join(', ')}.</>} />
                  )}
                  {units.length > 0 && general.map((issue, i) => (
                    <Alert key={i} type={issue.level} showIcon description={issue.message} />
                  ))}
                </Space>
              </Card>
            </Col>
          </GridRow>

          {units.length > 0 && library && (
            <ModelAssemblyFiles units={units} files={files.list} error={files.error} connected={connected}
              open={filesOpen ?? needs.length > 0} onOpenChange={setFilesOpen} opened={openedFile} onOpened={setOpenedFile}
              dynawoLibrary={availability.library_dir ?? ''} onCopyLibrary={() => setCopying(true)}
              onWritten={() => setReading(n => n + 1)} />
          )}
          {units.length > 0 && (
            <Spin spinning={!current && !!library}>
              <ModelAssemblyConnections kind="connect" title="Connections between the models" rows={suggested.data.connect} units={units}
                choices={draft.choices} manual={draft.manual} models={modelsByUnit} issues={issues}
                onChoices={choices => update(d => ({ ...d, choices }))} onManual={manual => update(d => ({ ...d, manual }))} />
              <ModelAssemblyConnections kind="initConnect" title="Connections between the INIT models" rows={suggested.data.init_connect} units={units}
                choices={draft.init_choices} manual={draft.init_manual} models={initsByUnit} issues={issues}
                onChoices={init_choices => update(d => ({ ...d, init_choices }))}
                onManual={init_manual => update(d => ({ ...d, init_manual }))} />
            </Spin>
          )}
          {units.length > 0 && library && <ModelAssemblyParameters units={units} reading={reading} />}
          {library && (
            <ModelAssemblyResult draft={draft} built={built} issues={checked.of === wanted ? checked.issues : null}
              usability={checked.of === wanted ? checked.usability : null} onRename={renames => update(d => renameUnits(d, renames))}
              openInit={built ? openInitInputs(suggested.data.init_connect, built.inits) : []} fileProblem={needs.length > 0 ? `${needs.map(needText).join(', ')}: see "Files of the models"` : null}
              compileProblems={availability.compile_problems} dynawoSources={availability.sources?.modelica ?? null} onSourcesClosed={reloadSources} onSaved={name => { update(d => ({ ...d, saved: name })); setSaves(n => n + 1) }}
              onCompiled={() => { setReading(n => n + 1); setSaves(n => n + 1) }} />
          )}
        </>
      )}
    </div>
  )
}
