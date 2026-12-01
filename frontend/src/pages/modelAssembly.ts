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
}

export interface Unit { id: string; model: string; init: string | null }
export interface Connection { id1: string; var1: string; id2: string; var2: string }
export interface Connector {
  name: string; type: string; direction: 'input' | 'output' | null; dims: string[]; description: string
}
export interface ModelInfo { name: string; connectors: Connector[] }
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
}

export const EMPTY_DRAFT: Draft = { name: 'NewModel', units: [], choices: {}, init_choices: {}, manual: [], init_manual: [] }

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
