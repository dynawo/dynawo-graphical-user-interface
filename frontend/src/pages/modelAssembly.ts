//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

// Model Assembly page: what the backend gives, and how the connections follow from the user's choices.

export interface ModelEntry { name: string; description: string; file: string }
export interface OmcMessage { message: string; file: string | null; line: number | null; column: number | null }
export interface FolderInfo { folder: string; library_dir: string; default: boolean; problems: OmcMessage[] }
export interface ModelsResponse extends FolderInfo { models: ModelEntry[]; inits: ModelEntry[] }
export interface Availability {
  library_dir: string | null; can_read: boolean; can_compile: boolean
  read_problems: string[]; compile_problems: string[]
  // Modelica folder of the Dynawo sources chosen for it, or (built) of those it was built from.
  sources: DynawoSources | null
}
export interface DynawoSources { modelica: string; built: boolean }

export interface Unit { id: string; model: string; init: string | null }
export interface Connection { id1: string; var1: string; id2: string; var2: string }
export interface Connector {
  name: string; type: string; direction: 'input' | 'output' | null; dims: string[]; description: string
}
export interface ModelInfo { name: string; description: string; connectors: Connector[] }
export interface InitCandidate { name: string; computed: number | null; needed: number; inputs: number | null }

export interface Candidate { unit: string; variable: string; reason: string }
// An input, or a connector without direction, and what it can be connected to.
export interface Row {
  unit: string; connector: Connector; candidates: Candidate[]; proposed: Candidate | null; state: string | null
}
export interface Suggestions { connect: Row[]; init_connect: Row[]; unreadable: string[] }
export interface Issue { level: 'error' | 'warning'; message: string; kind: ConnectionKind | null; index: number | null }
// With the row or manual line it is about.
export interface PlacedIssue extends Issue { row: string | null; manual: number | null }
export type ConnectionKind = 'connect' | 'initConnect'

// "unit.variable" -> "unit.variable" it is connected to, null to leave it open.
export type Choices = Record<string, string | null>
export interface Draft {
  name: string; units: Unit[]
  choices: Choices; init_choices: Choices
  manual: Connection[]; init_manual: Connection[]
  saved: string | null  // saved model it comes from
}

// An assembly read from a file; draft is null when there are several models to choose from.
export interface OpenedXml { models: string[]; draft: Draft | null; left_out: string[] }

export interface XmlModel { path: string; name: string; models: string[]; connections: number; in_dynawo: boolean }
export interface XmlFolder { folder: string; models: XmlModel[]; ignored: string[] }

/** The assemblies having every searched word in their name or in those of their models. */
export function searchXml(models: XmlModel[], search: string): XmlModel[] {
  const words = search.toLowerCase().split(/\s+/).filter(Boolean)
  return models.filter(m => {
    const text = `${m.name} ${m.models.map(n => n.slice(n.lastIndexOf('.') + 1)).join(' ')}`.toLowerCase()
    return words.every(w => text.includes(w))
  })
}

export const EMPTY_DRAFT: Draft = { name: 'NewModel', units: [], choices: {}, init_choices: {}, manual: [], init_manual: [], saved: null }

export const portKey = (unit: string, variable: string) => `${unit}.${variable}`
export const rowKey = (row: Row) => portKey(row.unit, row.connector.name)

// Unit ids have no dot.
export function splitPort(port: string): [string, string] {
  const dot = port.indexOf('.')
  return [port.slice(0, dot), port.slice(dot + 1)]
}

export const shortName = (model: string) => model.slice(model.lastIndexOf('.') + 1)

const proposedPort = (row: Row) => (row.proposed ? portKey(row.proposed.unit, row.proposed.variable) : null)

/** What a row is connected to: the user's choice, else the proposal. */
export function sourceOf(row: Row, choices: Choices): string | null {
  const choice = choices[rowKey(row)]
  return choice === undefined ? proposedPort(row) : choice
}

export const isChosen = (row: Row, choices: Choices) => {
  const choice = choices[rowKey(row)]
  return choice !== undefined && choice !== proposedPort(row)
}

/** Choices after the user set a row; choosing the proposal is not a choice. */
export function choose(row: Row, source: string | null, choices: Choices): Choices {
  const next = { ...choices }
  if (source === proposedPort(row)) delete next[rowKey(row)]
  else next[rowKey(row)] = source
  return next
}

export interface Built { connection: Connection; row: string | null; manual: number | null }

/** The connections of an assembly, each with the row or manual line it comes from. */
export function buildConnections(rows: Row[], choices: Choices, manual: Connection[]): Built[] {
  const built: Built[] = []
  const seen = new Set<string>()
  for (const row of rows) {
    const source = sourceOf(row, choices)
    if (source === null) continue
    const key = rowKey(row)
    // Two inputs can each be connected to the other.
    const pair = [key, source].sort().join(' ')
    if (seen.has(pair)) continue
    seen.add(pair)
    const [id2, var2] = splitPort(source)
    built.push({ connection: { id1: row.unit, var1: row.connector.name, id2, var2 }, row: key, manual: null })
  }
  manual.forEach((connection, index) => built.push({ connection, row: null, manual: index }))
  return built
}

/** Issues of a check, `connects` and `inits` being the connections it was given. */
export function placeIssues(issues: Issue[], connects: Built[], inits: Built[]): PlacedIssue[] {
  return issues.map(issue => {
    const built = issue.index === null ? undefined : (issue.kind === 'connect' ? connects : inits)[issue.index]
    return { ...issue, row: built?.row ?? null, manual: built?.manual ?? null }
  })
}

/** Every connected "unit.variable". */
export function connectedPorts(built: Built[]): Set<string> {
  return new Set(built.flatMap(({ connection: c }) => [portKey(c.id1, c.var1), portKey(c.id2, c.var2)]))
}

/** Choices on a variable its model no longer has; the units that cannot be read are left alone. */
export function staleChoices(rows: Row[], choices: Choices, readable: Set<string>): string[] {
  const known = new Set(rows.map(rowKey))
  return Object.keys(choices).filter(key => !known.has(key) && readable.has(splitPort(key)[0]))
}

/** Whether a row is shown at first: it needs a value, is connected, or was set by the user. */
export function isMainRow(row: Row, choices: Choices, connected: Set<string>, init: boolean): boolean {
  const key = rowKey(row)
  if (choices[key] !== undefined || connected.has(key)) return true
  if (row.connector.direction !== 'input') return false
  return init || row.state === 'to_connect' || row.state === 'no_extvar'
}

/** Rows by unit, in the order of the units of the assembly. */
export function byUnit(rows: Row[], units: Unit[]): { unit: string; rows: Row[] }[] {
  const order = [...new Set([...units.map(u => u.id), ...rows.map(r => r.unit)])]
  return order.map(unit => ({ unit, rows: rows.filter(r => r.unit === unit) })).filter(g => g.rows.length > 0)
}

export const canJoin = (a: Connector, b: Connector) =>
  a.type === b.type && a.dims.join() === b.dims.join()

// ── Units ────────────────────────────────────────────────────────────────────

export const IDENTIFIER = /^[A-Za-z][A-Za-z0-9_]*$/

function mapChoices(choices: Choices, rename: (port: string) => string): Choices {
  return Object.fromEntries(Object.entries(choices).map(([k, v]) => [rename(k), v === null ? null : rename(v)]))
}

export function renameUnit(draft: Draft, from: string, to: string): Draft {
  const id = (unit: string) => (unit === from ? to : unit)
  const port = (p: string) => { const [unit, variable] = splitPort(p); return portKey(id(unit), variable) }
  const connection = (c: Connection) => ({ ...c, id1: id(c.id1), id2: id(c.id2) })
  return {
    ...draft,
    units: draft.units.map(u => ({ ...u, id: id(u.id) })),
    choices: mapChoices(draft.choices, port),
    init_choices: mapChoices(draft.init_choices, port),
    manual: draft.manual.map(connection),
    init_manual: draft.init_manual.map(connection),
  }
}

/** Several units renamed at once. */
export const renameUnits = (draft: Draft, renames: Record<string, string>): Draft =>
  Object.entries(renames).reduce((d, [from, to]) => renameUnit(d, from, to), draft)

export function removeUnit(draft: Draft, unit: string): Draft {
  const of = (port: string | null) => port !== null && splitPort(port)[0] === unit
  const choices = (c: Choices) => Object.fromEntries(Object.entries(c).filter(([k, v]) => !of(k) && !of(v)))
  const manual = (m: Connection[]) => m.filter(c => c.id1 !== unit && c.id2 !== unit)
  return {
    ...draft,
    units: draft.units.filter(u => u.id !== unit),
    choices: choices(draft.choices),
    init_choices: choices(draft.init_choices),
    manual: manual(draft.manual),
    init_manual: manual(draft.init_manual),
  }
}

/** INIT model given to a model when it is added: one that follows the naming convention or computes some of its start values. */
export function proposedInit(model: string, candidates: InitCandidate[]): string | null {
  const first = candidates[0]
  return first && (first.name === `${model}_INIT` || (first.computed ?? 0) > 0) ? first.name : null
}

// ── Tree of models ───────────────────────────────────────────────────────────

export interface TreeNode { key: string; label: string; model?: ModelEntry; children?: TreeNode[] }

/** Models by package, those whose name or description has every searched word. */
export function modelTree(models: ModelEntry[], search: string): TreeNode[] {
  const words = search.toLowerCase().split(/\s+/).filter(Boolean)
  const roots: TreeNode[] = []
  const packages = new Map<string, TreeNode>()

  const childrenOf = (name: string): TreeNode[] => {
    if (!name) return roots
    let node = packages.get(name)
    if (!node) {
      node = { key: `package ${name}`, label: shortName(name), children: [] }
      packages.set(name, node)
      childrenOf(name.slice(0, Math.max(0, name.lastIndexOf('.')))).push(node)
    }
    return node.children!
  }

  for (const model of models) {
    const text = `${model.name} ${model.description}`.toLowerCase()
    if (!words.every(w => text.includes(w))) continue
    childrenOf(model.name.slice(0, Math.max(0, model.name.lastIndexOf('.'))))
      .push({ key: model.name, label: shortName(model.name), model })
  }
  return roots
}

/** Keys of the packages of a tree. */
export function packageKeys(nodes: TreeNode[]): string[] {
  return nodes.flatMap(n => (n.children ? [n.key, ...packageKeys(n.children)] : []))
}

/** Packages that are the only one at their level, from the top: nothing to choose there. */
export function singlePackages(nodes: TreeNode[]): string[] {
  return nodes.length === 1 && nodes[0].children ? [nodes[0].key, ...singlePackages(nodes[0].children)] : []
}

// ── Candidates ───────────────────────────────────────────────────────────────

const REASON_LABEL: [string, string][] = [
  ['same_name', 'Same name'],
  ['similar', 'Similar name or description'],
  ['same_quantity', 'Same quantity'],
  ['same_type', 'Other outputs of the same type'],
  ['shared_signal', 'Shared signal'],
]

/** Candidates of a row, grouped by why they are offered. */
export function candidateGroups(row: Row): { label: string; ports: string[] }[] {
  return REASON_LABEL
    .map(([reason, label]) => ({
      label: reason === 'shared_signal' && row.connector.direction === 'input' ? 'Inputs sharing the same signal' : label,
      ports: row.candidates.filter(c => c.reason === reason).map(c => portKey(c.unit, c.variable)),
    }))
    .filter(group => group.ports.length > 0)
}

// ── Files of the models ──────────────────────────────────────────────────────

export type FileState = 'ok' | 'missing' | 'different' | 'unreadable' | 'not_needed'
// undeclared: inputs and terminals not in the .extvar; unknown: declared there but no longer in the model;
// parameters: those not in the .mandatoryParam.
export interface FileStates {
  name: string; extvar: FileState | null; mandatory: FileState | null; error: string | null
  undeclared: string[]; unknown: string[]; parameters: string[]
}

export interface ExternalVariable { id: string; type: string; optional: boolean; default: string | null; size: number | null }
// source: where a declaration comes from, "file" when it is already there.
export interface DeclaredVariable extends ExternalVariable { source: 'file' | 'inherited' | 'model' }
export interface TypeDifference { id?: string; name?: string; file: string; model: string }
export interface FileReport<T> { path: string; token: string | null; state: FileState; types: TypeDifference[]; content: T[] }
export interface ExtvarReport extends FileReport<DeclaredVariable> { missing: DeclaredVariable[]; unknown: ExternalVariable[] }
export interface MandatoryParameter { name: string; type: string }
export interface MandatoryReport extends FileReport<MandatoryParameter> { missing: MandatoryParameter[]; unknown: MandatoryParameter[] }
export interface FilesResponse { name: string; extvar: ExtvarReport | null; mandatory: MandatoryReport }

export interface ParameterToGive { unit: string; name: string; type: string; description: string; init: boolean }
export interface UnitParameters { unit: string; parameters: ParameterToGive[]; error: string | null }

/** A list cut after the first names. */
export const fewNames = (names: string[], shown = 4) =>
  names.length > shown ? `${names.slice(0, shown).join(', ')} and ${names.length - shown} more` : names.join(', ')

/** Why the .extvar of a model has to be written, null when it has not: an .extvar is only needed for what the
 *  assembly leaves unconnected, and one that exists may leave out variables that have their equation in the model. */
export function extvarNeed(file: FileStates, units: Unit[], connected: Set<string>): string | null {
  if (file.extvar === 'unreadable') return 'The file cannot be read'
  if (file.unknown.length > 0) return `Declares ${fewNames(file.unknown)}, no longer in the model`
  if (file.extvar !== 'missing') return null
  const open = units.filter(u => u.model === file.name)
    .flatMap(u => file.undeclared.map(v => portKey(u.id, v))).filter(port => !connected.has(port))
  return open.length > 0 ? `Needed: ${fewNames(open)} not connected` : null
}

/** Why the .mandatoryParam of a model has to be written, null when it has not. */
export function mandatoryNeed(file: FileStates): string | null {
  if (file.mandatory === 'unreadable') return 'The file cannot be read'
  return file.parameters.length > 0 ? `Without ${fewNames(file.parameters)}` : null
}

export type FileKind = 'extvar' | 'mandatory'
// A file a model needs written: missing, or to update.
export interface FileNeed { name: string; kind: FileKind; missing: boolean; reason: string }

/** The files the models of an assembly need written. */
export function fileNeeds(files: FileStates[], units: Unit[], connected: Set<string>): FileNeed[] {
  return files.flatMap(file => ([
    ['extvar', extvarNeed(file, units, connected)], ['mandatory', mandatoryNeed(file)],
  ] as [FileKind, string | null][]).flatMap(([kind, reason]) => (reason === null ? [] : [{
    name: file.name, kind, reason, missing: file[kind] === 'missing',
  }])))
}

export const needLabel = (need: FileNeed) => (need.missing ? 'missing' : 'to update')

/** e.g. "MyVR.extvar missing". */
export const needText = (need: FileNeed) =>
  `${shortName(need.name)}.${need.kind === 'extvar' ? 'extvar' : 'mandatoryParam'} ${needLabel(need)}`

/** Number of files to write. */
export const filesToWrite = (files: FileStates[], units: Unit[], connected: Set<string>) =>
  files.reduce((n, f) => n + Number(extvarNeed(f, units, connected) !== null) + Number(mandatoryNeed(f) !== null)
    + Number(f.error !== null), 0)

// How an external variable gets its value when it is not connected in the assembly.
export type Need = 'connect' | 'optional' | 'default'
export interface EditedVariable extends DeclaredVariable { declared: boolean }

export const needOf = (v: ExternalVariable): Need => (v.default !== null ? 'default' : v.optional ? 'optional' : 'connect')

export function withNeed(v: EditedVariable, need: Need): EditedVariable {
  const first = v.type.startsWith('discrete') || v.type === 'boolean' ? 'false' : '0'
  return { ...v, optional: need === 'optional', default: need === 'default' ? v.default ?? first : null }
}

/** Why a variable cannot be written, null when it can. */
export function variableProblem(v: EditedVariable): string | null {
  if (v.default !== null && !/^(true|false|[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?)$/.test(v.default)) {
    return 'A number, true or false'
  }
  if (v.type.endsWith('Array') && !(v.size !== null && v.size > 0)) return 'An array needs its size'
  return null
}

/** The variables to write in an .extvar. */
export const variablesToWrite = (variables: EditedVariable[]): ExternalVariable[] =>
  variables.filter(v => v.declared).map(({ id, type, optional, default: value, size }) => ({ id, type, optional, default: value, size }))

/** Whether a folder is in another, or is that folder. */
export const isInside = (folder: string, parent: string) =>
  parent !== '' && (folder === parent || folder.startsWith(`${parent}/`))

// ── Result ───────────────────────────────────────────────────────────────────

/** Inputs of the INIT models that nothing gives. */
export function openInitInputs(rows: Row[], built: Built[]): string[] {
  const connected = connectedPorts(built)
  return rows.filter(r => r.connector.direction === 'input').map(rowKey).filter(key => !connected.has(key))
}

// Whether PowSyBl can use the assembly: in these categories, or once ids are changed, or what the closest category lacks.
export interface Usability {
  categories: string[]; renames: Record<string, string>; closest: string | null; missing: string[]
}

export interface Compilation {
  name: string; dynawo: string; state: 'running' | 'succeeded' | 'failed' | 'cancelled'
  stage: string; stages: string[]; elapsed: number; message: string | null; errors: OmcMessage[]
}

export const STAGE_LABEL: Record<string, string> = {
  preparing: 'Preparing', translating: 'Modelica to C++', compiling: 'C++ compilation', describing: 'Description', adding: 'Adding',
}

/** What the user can do about a failed compilation, when the errors do not say. */
export function failureHints(compilation: Compilation, openInit: string[]): string[] {
  const unbalanced = compilation.errors.filter(e => e.message.includes('Too few equations'))
  if (unbalanced.length === 0) return []
  if (unbalanced.some(e => e.message.startsWith('INIT models'))) {
    return [openInit.length > 0 ? `Inputs of the INIT models not connected: ${fewNames(openInit, 8)}`
      : 'An INIT model has an input or a parameter that nothing gives']
  }
  return ['An input or a terminal is neither connected nor in the .extvar of its model: see the connections marked "no .extvar" or "not in the .extvar"']
}

// ── Saved models ─────────────────────────────────────────────────────────────

export interface SavedModel {
  name: string; saved: string; folder: string; default_folder: boolean; folder_exists: boolean; models: string[]
  state: 'compiled' | 'changed' | 'not_here' | 'never'; changes: string[]; others: string[]
}

/** State of a saved model for the selected Dynawo, in one line. */
export function savedState(model: SavedModel): { label: string; color?: string; help: string } {
  switch (model.state) {
    case 'compiled': return { label: 'compiled', color: 'green', help: 'In the selected Dynawo, up to date' }
    case 'changed': return { label: 'changed since', color: 'orange', help: `Changed since it was compiled: ${fewNames(model.changes)}` }
    case 'not_here': return {
      label: 'not in this Dynawo', color: 'blue',
      help: model.others.length > 0 ? `Compiled with ${model.others.join(', ')}` : 'No longer in the selected Dynawo as it was compiled',
    }
    default: return { label: 'not compiled', help: 'Saved, never compiled' }
  }
}

// ── Dynawo sources ───────────────────────────────────────────────────────────

export interface SourceLine { text: string; added: boolean }
// fix: the line that can be added for it, shown with those around it; needs: the copy writing the file it names.
export interface SourceIssue {
  message: string; fix: { id: string; path: string; lines: SourceLine[]; needs?: string | null } | null
}
export type SourceState = 'new' | 'same' | 'different'
// Files of a model copied into the sources; name: null until its package is chosen. reason: own, a model of
// yours; page, a file written on the page; missing, not in the sources; differs, another version or changed by
// hand. proposed: made unless refused. diff: changes to the file of the sources.
export interface SourceCopy {
  id: string; model: string; name: string | null; package: string | null; state: SourceState
  reason: 'own' | 'page' | 'missing' | 'differs'; proposed: boolean
  files: { source: string; target: string; state: SourceState; content: string; diff: string }[]
}
export interface SourcesPlan {
  modelica: string; version: string | null; dynawo_version: string | null
  xml_path: string; xml: string; xml_state: SourceState
  cmake_path: string; cmake: SourceLine[]  // empty when already listed
  token: string; issues: SourceIssue[]
  copies: SourceCopy[]; packages: string[]  // packages: those an own model can go to
  repository: string | null  // top of the git clone
  repository_host: string | null  // the same, as the host sees it when the GUI runs in Docker
}

/** Copies of own models made, by id: those not refused, with a package. */
export const chosenCopies = (plan: SourcesPlan, refused: Set<string>): string[] =>
  plan.copies.flatMap(c => (c.name !== null && !refused.has(c.id) ? [c.id] : []))

/** Lines that can be added for the models, by id, but those refused or whose copy is not made. */
export const chosenFixes = (plan: SourcesPlan, refused: Set<string>): string[] => {
  const copies = new Set(chosenCopies(plan, refused))
  return plan.issues.flatMap(i => (i.fix && !refused.has(i.fix.id) && (!i.fix.needs || copies.has(i.fix.needs))
    ? [i.fix.id] : []))
}

/** Whether a plan changes something. */
export const changesSources = (plan: SourcesPlan, refused: Set<string>) =>
  plan.xml_state !== 'same' || plan.cmake.length > 0 || chosenFixes(plan, refused).length > 0
  || chosenCopies(plan, refused).length > 0

/** A file of the clone as the host sees it: `host` is the top of the clone there. */
export function onHost(file: string, repository: string, host: string): string {
  if (!file.startsWith(`${repository}/`)) return file
  const separator = host.includes('\\') || /^[A-Za-z]:/.test(host) ? '\\' : '/'
  return host.replace(/[\\/]+$/, '') + separator + file.slice(repository.length + 1).split('/').join(separator)
}

/** Git commands to commit and push the files written, from the top of the clone, with a branch named after
 * the Dynawo issue, as Dynawo asks. `fork`: the GitHub login whose fork is pushed to; null for dynawo/dynawo.
 * `host`: the top of the clone as the host sees it, where the commands are run. */
export function gitCommands(repository: string, written: string[], name: string, issue: string,
  fork: string | null = null, host: string = repository): string {
  const relative = written.map(f => (f.startsWith(`${repository}/`) ? f.slice(repository.length + 1) : f))
  const quote = (path: string) => (/^[\w./-]+$/.test(path) ? path : `'${path.replace(/'/g, "'\\''")}'`)
  const number = /^\d+$/.test(issue) ? issue : 'NUMBER'
  const branch = `${number}_add_${name}`
  const login = fork && /^[\w-]+$/.test(fork) ? fork : 'YOUR_LOGIN'
  return [
    `cd ${quote(host)}`,
    `git checkout -b ${branch}`,
    `git add ${relative.map(quote).join(' ')}`,
    `git commit -m "Add the preassembled model ${name}"`,
    ...(fork === null ? [`git push -u origin ${branch}`]
      : [`git remote add fork https://github.com/${login}/dynawo.git`, `git push -u fork ${branch}`]),
  ].join('\n')
}
