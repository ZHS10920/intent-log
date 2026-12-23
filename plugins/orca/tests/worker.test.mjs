import { test } from 'node:test'
import assert from 'node:assert/strict'
import { bridge, runPython } from '../worker.mjs'

const paths = ['/demo/Orders', '/demo/Client', '/demo/Format']
const rows = paths.map((path, id) => ({path, id: String(id), kind:'worktree', projectId:'repo', hostId:'local'}))
const info = {versions: {A:['2','1'],B:['2','1'],C:['2','1']}, suite:'suite'}

function harness(run = async () => info, workspaces = structuredClone(rows)) {
  const host = {call: async name => {
    assert.equal(name, 'workspace.list')
    return {workspaces}
  }}
  return {request: bridge(host, paths, run), workspaces}
}

test('AC-01/04 filter by exact path, host, identity and project, recheck before compare', async () => {
  for (const change of [{hostId:'ssh:x'}, {hostId:null}, {kind:'folder'}, {projectId:'other'},
                        {path:'/other'}, {id:'0'}]) {
    const {request, workspaces} = harness()
    Object.assign(workspaces[1], change)
    assert.ok((await request({op:'preview'})).error)
  }
  const {request, workspaces} = harness()
  const preview = await request({op:'preview'})
  assert.deepEqual(preview.versions, info.versions)
  workspaces.reverse()
  assert.ok(!(await request({op:'compare', preview, commits:{}})).error)
  workspaces[0].id = 'replacement'
  assert.ok((await request({op:'compare', preview, commits:{}})).error)
  workspaces.pop()
  assert.ok((await request({op:'preview'})).error)
})

test('AC-06 one comparison, cancellation suppresses stale success, new attempt works', async () => {
  let finish, count = 0
  const {request} = harness(async (msg) => {
    if (msg.op === 'preview') return info
    if (++count === 1) await new Promise(resolve => {finish = resolve})
    return {new: []}
  })
  const preview = await request({op:'preview'})
  const msg = {op:'compare', preview, commits:{}}
  const cancel = new AbortController()
  const first = request(msg, cancel.signal)
  await new Promise(resolve => setImmediate(resolve))
  assert.ok((await request(msg)).error)
  assert.equal(count, 1)
  cancel.abort()
  finish()
  assert.ok((await first).error)
  assert.deepEqual((await request(msg)).new, [])
})

test('AC-05 unavailable interpreter or host cannot produce a green result', async () => {
  await assert.rejects(runPython({}, new AbortController().signal, '/missing/python'))
  const {request} = harness(async () => { throw Error('PRIVATE') })
  const response = await request({op:'preview'})
  assert.ok(response.error)
  assert.ok(!response.error.includes('PRIVATE'))
})

test('AC-04/06 reject a stale preview response and an ambiguous worktree list', async () => {
  const cancel = new AbortController()
  const {request} = harness(async () => {
    cancel.abort()
    return info
  })
  assert.ok((await request({op:'preview'}, cancel.signal)).error)
  const duplicate = harness(undefined, [...rows,rows[0]])
  assert.ok((await duplicate.request({op:'preview'})).error)
})

test('AC-06 child cancellation waits for exit and rejects rather than returning output', async () => {
  const cancel = new AbortController()
  const pending = runPython({op:'preview'}, cancel.signal)
  cancel.abort()
  await assert.rejects(pending)
})

test('AC-01/06 simultaneous panel mounts can both preview without reserving a comparison', async () => {
  const {request} = harness()
  const responses = await Promise.all([request({op:'preview'}),request({op:'preview'})])
  for (const response of responses) assert.deepEqual(response.versions, info.versions)
})
