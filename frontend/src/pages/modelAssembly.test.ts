//
// Copyright (c) 2026, RTE (http://www.rte-france.com)
// See AUTHORS.txt
// All rights reserved.
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, you can obtain one at http://mozilla.org/MPL/2.0/.
// SPDX-License-Identifier: MPL-2.0
//

import { describe, expect, it } from 'vitest'
import {
  buildConnections, byUnit, candidateGroups, changesSources, chosenCopies, chosenFixes, gitCommands, onHost, extvarNeed, failureHints, fileNeeds, filesToWrite, needText, isInside, mandatoryNeed, needOf, openInitInputs, variableProblem, variablesToWrite, withNeed, choose, connectedPorts, isChosen, isMainRow, modelTree, packageKeys, placeIssues, proposedInit,
  removeUnit, renameUnit, renameUnits, savedState, searchXml, singlePackages, sourceOf, splitPort, staleChoices, EMPTY_DRAFT,
  type Compilation, type Connector, type Draft, type EditedVariable, type FileStates, type Row, type SavedModel, type SourcesPlan,
} from './modelAssembly'

const input = (name: string): Connector => ({ name, type: 'Real', direction: 'input', dims: [], description: '' })

// `sources`: candidates as "unit.variable", the first being the proposal.
function row(unit: string, variable: string, sources: string[] = [], extra: Partial<Row> = {}): Row {
  const candidates = sources.map(s => {
    const [u, v] = splitPort(s)
    return { unit: u, variable: v, reason: 'same_name' }
  })
  return { unit, connector: input(variable), candidates, proposed: candidates[0] ?? null, state: 'to_connect', ...extra }
}

const GEN = row('gen', 'efdPu', ['reg.efdPu', 'gov.other'])
const REG = row('reg', 'UsPu', ['gen.UStatorPu'])

describe('connections', () => {
  it('follow the proposals until the user chooses', () => {
    expect(buildConnections([GEN, REG], {}, []).map(b => b.connection)).toEqual([
      { id1: 'gen', var1: 'efdPu', id2: 'reg', var2: 'efdPu' },
      { id1: 'reg', var1: 'UsPu', id2: 'gen', var2: 'UStatorPu' },
    ])
  })

  it('follow the choices, left open included', () => {
    const choices = choose(REG, null, choose(GEN, 'gov.other', {}))
    expect(choices).toEqual({ 'gen.efdPu': 'gov.other', 'reg.UsPu': null })
    expect(buildConnections([GEN, REG], choices, []).map(b => b.connection.id2)).toEqual(['gov'])
    expect(isChosen(GEN, choices)).toBe(true)
  })

  it('choosing the proposal again forgets the choice', () => {
    expect(choose(GEN, 'reg.efdPu', { 'gen.efdPu': 'gov.other' })).toEqual({})
    expect(sourceOf(GEN, {})).toBe('reg.efdPu')
  })

  it('two inputs chosen for each other give one connection', () => {
    const rows = [row('a', 'x', ['b.y']), row('b', 'y', ['a.x'])]
    const built = buildConnections(rows, {}, [])
    expect(built).toHaveLength(1)
    expect(connectedPorts(built)).toEqual(new Set(['a.x', 'b.y']))
  })

  it('tell where each one comes from', () => {
    const manual = { id1: 'a', var1: 'x', id2: 'b', var2: 'y' }
    const built = buildConnections([GEN], {}, [manual])
    expect(built.map(b => [b.row, b.manual])).toEqual([['gen.efdPu', null], [null, 0]])
  })
})

describe('issues', () => {
  it('are placed on the row or manual line of their connection', () => {
    const connects = buildConnections([GEN], {}, [{ id1: 'a', var1: 'x', id2: 'b', var2: 'y' }])
    const issue = (kind: 'connect' | 'initConnect' | null, index: number | null) =>
      ({ level: 'error' as const, message: 'm', kind, index })
    const placed = placeIssues([issue('connect', 0), issue('connect', 1), issue('initConnect', null), issue(null, null)], connects, [])
    expect(placed.map(i => [i.row, i.manual])).toEqual([['gen.efdPu', null], [null, 0], [null, null], [null, null]])
  })
})

describe('rows', () => {
  it('are grouped by unit, in the order of the assembly', () => {
    const units = [{ id: 'reg', model: 'A.Reg', init: null }, { id: 'gen', model: 'A.Gen', init: null }]
    const rows = [GEN, REG, row('gen', 'PmPu'), row('extra', 'x')]
    expect(byUnit(rows, units).map(g => [g.unit, g.rows.map(r => r.connector.name)])).toEqual([
      ['reg', ['UsPu']], ['gen', ['efdPu', 'PmPu']], ['extra', ['x']]])
  })

  it('shown at first are those that need a value, are connected or were set', () => {
    const optional = row('gov', 'p', [], { state: 'optional' })
    const terminal = row('gen', 'terminal', [], { state: null })
    terminal.connector = { ...terminal.connector, direction: null }
    const main = (r: Row, choices = {}, connected = new Set<string>()) => isMainRow(r, choices, connected, false)
    expect([main(GEN), main(optional), main(terminal)]).toEqual([true, false, false])
    expect(main(optional, { 'gov.p': null })).toBe(true)
    expect(main(optional, {}, new Set(['gov.p']))).toBe(true)
    expect(isMainRow(optional, {}, new Set(), true)).toBe(true)
  })

  it('that no longer exist are reported, except for models that cannot be read', () => {
    const choices = { 'gen.efdPu': null, 'gen.gone': 'reg.y', 'broken.x': null }
    expect(staleChoices([GEN], choices, new Set(['gen']))).toEqual(['gen.gone'])
  })

  it('offer their candidates by reason', () => {
    const r = row('gen', 'efdPu')
    r.candidates = [
      { unit: 'reg', variable: 'a', reason: 'same_type' },
      { unit: 'reg', variable: 'b', reason: 'same_name' },
      { unit: 'reg', variable: 'c', reason: 'shared_signal' },
    ]
    expect(candidateGroups(r)).toEqual([
      { label: 'Same name', ports: ['reg.b'] },
      { label: 'Other outputs of the same type', ports: ['reg.a'] },
      { label: 'Inputs sharing the same signal', ports: ['reg.c'] },
    ])
  })
})

describe('units', () => {
  const draft: Draft = {
    ...EMPTY_DRAFT,
    units: [{ id: 'gen', model: 'A.Gen', init: null }, { id: 'reg', model: 'A.Reg', init: null }],
    choices: { 'gen.efdPu': 'reg.efdPu', 'reg.UsPu': null },
    init_choices: { 'reg.x': 'gen.y' },
    manual: [{ id1: 'gen', var1: 'a', id2: 'reg', var2: 'b' }],
  }

  it('renamed, keep their connections', () => {
    const renamed = renameUnit(draft, 'reg', 'avr')
    expect(renamed.units.map(u => u.id)).toEqual(['gen', 'avr'])
    expect(renamed.choices).toEqual({ 'gen.efdPu': 'avr.efdPu', 'avr.UsPu': null })
    expect(renamed.init_choices).toEqual({ 'avr.x': 'gen.y' })
    expect(renamed.manual[0].id2).toBe('avr')
  })

  it('are renamed several at once', () => {
    expect(renameUnits(draft, { gen: 'generator', reg: 'avr' }).choices).toEqual({ 'generator.efdPu': 'avr.efdPu', 'avr.UsPu': null })
  })

  it('removed, lose what concerned them', () => {
    const removed = removeUnit(draft, 'reg')
    expect(removed.units.map(u => u.id)).toEqual(['gen'])
    expect([removed.choices, removed.init_choices, removed.manual]).toEqual([{}, {}, []])
  })
})

describe('proposed INIT model', () => {
  it('follows the naming convention or computes start values', () => {
    expect(proposedInit('A.Gen', [{ name: 'A.Gen_INIT', computed: 0, needed: 3, inputs: 0 }])).toBe('A.Gen_INIT')
    expect(proposedInit('A.Gen', [{ name: 'A.Other_INIT', computed: 2, needed: 3, inputs: 0 }])).toBe('A.Other_INIT')
    expect(proposedInit('A.Gen', [{ name: 'A.Other_INIT', computed: 0, needed: 3, inputs: 0 }])).toBeNull()
    expect(proposedInit('A.Gen', [])).toBeNull()
  })
})

describe('tree of models', () => {
  const models = [
    { name: 'Dynawo.Machines.Gen', description: 'A generator', file: '' },
    { name: 'Dynawo.Controls.VR.Reg', description: 'Voltage regulator', file: '' },
    { name: 'Mine', description: '', file: '' },
  ]

  it('follows the packages', () => {
    const tree = modelTree(models, '')
    expect(tree.map(n => n.label)).toEqual(['Dynawo', 'Mine'])
    expect(tree[0].children!.map(n => n.label)).toEqual(['Machines', 'Controls'])
    expect(tree[1].model?.name).toBe('Mine')
  })

  it('keeps the models having every searched word, in their name or description', () => {
    const tree = modelTree(models, 'VOLTAGE reg')
    expect(packageKeys(tree)).toEqual(['package Dynawo', 'package Dynawo.Controls', 'package Dynawo.Controls.VR'])
    expect(singlePackages(tree)).toEqual(packageKeys(tree))
    expect(modelTree(models, 'nothing')).toEqual([])
  })

  it('opens only the packages without alternative', () => {
    expect(singlePackages(modelTree(models.slice(0, 2), ''))).toEqual(['package Dynawo'])
  })
})

describe('files of the models', () => {
  const edited = (extra: Partial<EditedVariable> = {}): EditedVariable =>
    ({ id: 'x', type: 'continuous', optional: false, default: null, size: null, source: 'file', declared: true, ...extra })

  const file = (extra: Partial<FileStates> = {}): FileStates =>
    ({ name: 'A.Reg', extvar: 'ok', mandatory: 'ok', error: null, undeclared: [], unknown: [], parameters: [], ...extra })
  const regs = [{ id: 'r1', model: 'A.Reg', init: null }, { id: 'r2', model: 'A.Reg', init: null }]

  it('an .extvar is needed only for what is left unconnected', () => {
    const missing = file({ extvar: 'missing', undeclared: ['x'] })
    expect(extvarNeed(missing, regs, new Set(['r1.x']))).toBe('Needed: r2.x not connected')
    expect(extvarNeed(missing, regs, new Set(['r1.x', 'r2.x']))).toBeNull()
  })

  it('an .extvar that exists may leave out variables, not declare some the model no longer has', () => {
    expect(extvarNeed(file({ extvar: 'different', undeclared: ['x'] }), regs, new Set())).toBeNull()
    expect(extvarNeed(file({ extvar: 'different', unknown: ['old'] }), regs, new Set())).toContain('old')
  })

  it('a .mandatoryParam needs every parameter, extra ones do not matter', () => {
    expect(mandatoryNeed(file({ mandatory: 'different' }))).toBeNull()
    expect(mandatoryNeed(file({ mandatory: 'different', parameters: ['K'] }))).toBe('Without K')
    expect(mandatoryNeed(file({ parameters: ['a', 'b', 'c', 'd', 'e', 'f'] }))).toBe('Without a, b, c, d and 2 more')
  })

  it('are listed with what to do for them', () => {
    const files = [file({ name: 'A.Reg', extvar: 'missing', undeclared: ['x'], mandatory: 'different', parameters: ['K'] }), file({ name: 'A.Gen' })]
    expect(fileNeeds(files, regs, new Set(['r1.x'])).map(needText)).toEqual(['Reg.extvar missing', 'Reg.mandatoryParam to update'])
    expect(fileNeeds(files, regs, new Set(['r1.x', 'r2.x'])).map(needText)).toEqual(['Reg.mandatoryParam to update'])
  })

  it('are counted when they have to be written', () => {
    const files = [file(), file({ extvar: 'missing', undeclared: ['x'], parameters: ['K'] }), file({ error: 'cannot be read' })]
    expect(filesToWrite(files, regs, new Set())).toBe(3)
    expect(filesToWrite([file()], regs, new Set())).toBe(0)
  })

  it('an external variable is to connect, optional, or has a default value', () => {
    expect([edited(), edited({ optional: true }), edited({ default: '0', optional: true })].map(needOf))
      .toEqual(['connect', 'optional', 'default'])
    expect(withNeed(edited(), 'default').default).toBe('0')
    expect(withNeed(edited({ type: 'discrete' }), 'default').default).toBe('false')
    expect(withNeed(edited({ default: '3' }), 'default').default).toBe('3')
    expect(withNeed(edited({ default: '3' }), 'optional')).toMatchObject({ optional: true, default: null })
  })

  it('refuse a default value that is not one, and an array without size', () => {
    expect(variableProblem(edited({ default: '-1.5e3' }))).toBeNull()
    expect(variableProblem(edited({ default: 'high' }))).not.toBeNull()
    expect(variableProblem(edited({ type: 'continuousArray' }))).not.toBeNull()
    expect(variableProblem(edited({ type: 'continuousArray', size: 2 }))).toBeNull()
  })

  it('hold the variables kept', () => {
    expect(variablesToWrite([edited(), edited({ id: 'y', declared: false })]))
      .toEqual([{ id: 'x', type: 'continuous', optional: false, default: null, size: null }])
  })

  it('are in a folder or not', () => {
    expect([isInside('/d/ddb', '/d/ddb'), isInside('/d/ddb/Dynawo', '/d/ddb'), isInside('/d/ddb2', '/d/ddb'), isInside('/d', '')])
      .toEqual([true, true, false, false])
  })
})

describe('compilation', () => {
  const failed = (...messages: string[]): Compilation => ({
    name: 'My', dynawo: '/d', state: 'failed', stage: 'translating', stages: [], elapsed: 3, message: 'cannot be compiled',
    errors: messages.map(message => ({ message, file: null, line: null, column: null })),
  })

  it('needs every input of the INIT models', () => {
    const open = row('reg', 'Us0Pu')
    expect(openInitInputs([GEN, open], buildConnections([GEN, open], {}, []))).toEqual(['reg.Us0Pu'])
  })

  it('that fails with too few equations says where to look', () => {
    expect(failureHints(failed('INIT models: Too few equations'), ['reg.Us0Pu'])[0]).toContain('reg.Us0Pu')
    expect(failureHints(failed('Too few equations'), [])[0]).toContain('.extvar')
    expect(failureHints(failed('Variable x not found'), ['reg.Us0Pu'])).toEqual([])
  })
})

describe('state of a saved model', () => {
  const saved = (extra: Partial<SavedModel>): SavedModel => ({
    name: 'My', saved: '', folder: '/ddb', default_folder: true, folder_exists: true, models: [], state: 'never', changes: [], others: [], ...extra,
  })

  it('says what changed, or where it was compiled', () => {
    expect(savedState(saved({ state: 'changed', changes: ['Own.mo'] })).help).toContain('Own.mo')
    expect(savedState(saved({ state: 'not_here', others: ['/d1'] })).help).toBe('Compiled with /d1')
    expect(savedState(saved({ state: 'not_here' })).help).toContain('No longer')
    expect(savedState(saved({})).label).toBe('not compiled')
  })
})

describe('assemblies of a folder', () => {
  const xml = (name: string, ...models: string[]) => ({ path: '', name, models, connections: 0, in_dynawo: false })

  it('are searched by their name and the names of their models', () => {
    const models = [xml('GenA', 'P.Gen', 'P.St4b'), xml('GenB', 'P.Gen', 'St4b.Other')]
    expect(searchXml(models, 'gen ST4B').map(m => m.name)).toEqual(['GenA'])
    expect(searchXml(models, '')).toHaveLength(2)
  })
})

describe('plan of the sources', () => {
  const plan = (extra: Partial<SourcesPlan>): SourcesPlan => ({
    modelica: '', version: null, dynawo_version: null, xml_path: '', xml: '', xml_state: 'same', cmake_path: '', cmake: [], token: '', issues: [],
    copies: [], packages: [], repository: null, repository_host: null, ...extra,
  })

  it('changes something unless the assembly is already there and listed', () => {
    const changes = (extra: Partial<SourcesPlan>, ...refused: string[]) => changesSources(plan(extra), new Set(refused))
    expect(changes({})).toBe(false)
    expect(changes({ xml_state: 'different' })).toBe(true)
    expect(changes({ cmake: [{ text: '  A.xml', added: true }] })).toBe(true)
    const issues = [{ message: 'a', fix: { id: 'f', path: '', lines: [] } }, { message: 'b', fix: null }]
    expect([changes({ issues }), changes({ issues }, 'f')]).toEqual([true, false])
  })

  it('makes the lines proposed but those refused', () => {
    const issues = ['f', 'g'].map(id => ({ message: id, fix: { id, path: '', lines: [] } }))
    expect(chosenFixes(plan({ issues }), new Set(['f']))).toEqual(['g'])
  })

  it('copies the own models placed and not refused, with the lines for their files', () => {
    const copy = (model: string, name: string | null) =>
      ({ id: `copy:${model}`, model, name, package: null, state: 'new' as const, reason: 'own' as const, proposed: true, files: [] })
    const copies = [copy('A', 'Dynawo.P.A'), copy('B', null), copy('C', 'Dynawo.P.C')]
    const issues = [{ message: 'a', fix: { id: 'a.mo', path: '', lines: [], needs: 'copy:A' } },
      { message: 'c', fix: { id: 'c.mo', path: '', lines: [], needs: 'copy:C' } }]
    expect(chosenCopies(plan({ copies }), new Set(['copy:C']))).toEqual(['copy:A'])
    expect(chosenFixes(plan({ copies, issues }), new Set(['copy:C']))).toEqual(['a.mo'])
    expect(changesSources(plan({ copies }), new Set(['copy:A', 'copy:C']))).toBe(false)
  })

  it('gives the git commands from the top of the clone', () => {
    const commands = gitCommands('/src/dynawo', ['/src/dynawo/a/M.xml', '/src/dynawo/b c/N.mo'], 'M', '42').split('\n')
    expect(commands[0]).toBe('cd /src/dynawo')
    expect(commands[1]).toBe('git checkout -b 42_add_M')
    expect(commands[2]).toBe("git add a/M.xml 'b c/N.mo'")
    expect(commands[3]).toBe('git commit -m "Add the preassembled model M"')
    expect(commands[4]).toBe('git push -u origin 42_add_M')
    expect(gitCommands('/s', [], 'M', '').split('\n')[1]).toBe('git checkout -b NUMBER_add_M')
    expect(gitCommands('/s', [], 'M', '42', 'me').split('\n').slice(4)).toEqual([
      'git remote add fork https://github.com/me/dynawo.git', 'git push -u fork 42_add_M'])
  })

  it('gives the paths of the host when the GUI runs in Docker', () => {
    expect(gitCommands('/data/work/dynawo', [], 'M', '42', null, 'C:\\me\\work\\dynawo').split('\n')[0])
      .toBe("cd 'C:\\me\\work\\dynawo'")
    expect(onHost('/data/work/dynawo/a/M.xml', '/data/work/dynawo', 'C:\\me\\work\\dynawo')).toBe('C:\\me\\work\\dynawo\\a\\M.xml')
    expect(onHost('/data/work/dynawo/a/M.xml', '/data/work/dynawo', '/home/me/work/dynawo')).toBe('/home/me/work/dynawo/a/M.xml')
  })
})
