import {test} from 'node:test'
import assert from 'node:assert/strict'
import {probe} from '../probe.mjs'

const root = '/private/tmp/intent-d05-abcdefgh'
const workspace = {id:'identity:wt2:local:a', kind:'worktree', hostId:'local',
  projectId:'project', path:root+'/sample/Orders', branch:'orders-seed'}
const hook = {agent:'aider', workspaceKind:'worktree', workspaceId:'project::'+workspace.path,
  terminalId:'term_01',command:'aider',env:{}}
const hello = {v:1,handle:'term_01',cwd:workspace.path,pid:1001}
const start = {op:'launch',attempt:'A'}
function fake(options={}) {
  const calls = [], closed = [], writes = []
  let token, delayed, answer, ended=false
  const wire = {write:value=>writes.push(value),end:()=>{ended=true}}
  const reply = (p={}) => api.receive({...hello,token,...p},wire)
  const invoke = (h={})=>api.hook({...hook,...h},e=>{
    token = e.env.INTENT_PROBE
    assert.match(e.command,options.live ? /agent_child/ : /sandbox-exec/)
    return e
  })
  const host={async call(method,args) {
    calls.push(method)
    switch(method) {
      case 'workspace.list': return {workspaces:[workspace],truncated:false,...options.list}
      case 'terminal.list': return {terminals:closed.length?[]:[{id:'term_01'}],
        truncated:false,...options.terminals}
      case 'terminal.close': closed.push(args.terminalId); return {closed:true}
      case 'agent.launch':
        assert.deepEqual(args,{workspaceId:workspace.id,agent:'aider'})
        if (options.before) await options.before()
        if (!options.miss) answer=invoke(options.hook)
        if (options.early) reply()
        if (options.held) await new Promise(resolve=>{delayed=resolve})
        if (options.lost) throw Error('lost receipt')
        return {terminalId:options.returned || 'term_01'}
      default: assert.fail(method)
    }
  }}
  const api=probe(host,root,'project',()=>true,options.live ? {run:'0123456789abcdef'} : null)
  return {api,calls,closed,writes,reply,invoke,release:()=>delayed(),ended:()=>ended,result:()=>answer}
}

test('AC-08a both receipt orders, status and duplicate requests open only once',async()=>{
  for (const early of [false,true]) {
    const f=fake({early})
    await Promise.all([f.api.request(start), f.api.request(start)])
    if (!early) {
      assert.equal(f.writes.length,0)
      f.reply()
    }
    const state=await f.api.request({op:'status',attempt:'A'})
    assert.equal(state.status,'matched')
    assert.deepEqual([state.hook,state.host,state.process],Array(3).fill(hook.terminalId))
    assert.equal(f.calls.filter(m=>m==='agent.launch').length,1)
    assert.equal(f.writes.length,1)
    await f.api.request({op:'cancel',attempt:'A'})
    assert.deepEqual(f.closed,['term_01'])
    assert.ok(f.ended())
    await f.api.request(start)
    assert.equal(f.calls.filter(m=>m==='agent.launch').length,1)
  }
})

test('AC-08a missing, mismatched and unlisted handles never grant a lease',async()=>{
  for (const options of [{miss:true},{hook:{terminalId:undefined}},{hook:{workspaceId:'elsewhere'}},
      {hook:{agent:'codex'}},{returned:'other'},{terminals:{truncated:true}},
      {terminals:{terminals:[]}},{lost:true,early:true}]) {
    const f=fake(options)
    await f.api.request(start)
    assert.equal(f.writes.length,0)
    assert.notEqual((await f.api.request({op:'status',attempt:'A'})).status,'matched')
    assert.ok(!f.closed.includes('other'))
    await f.api.shutdown()
  }
})

test('AC-08a wrong workspace, stale branch and truncated lists refuse before launch',async()=>{
  for (const list of [{truncated:true},{workspaces:[workspace,workspace]},
    ...[{id:''},{hostId:'ssh:x'},{branch:'other'},{path:'/tmp'},{projectId:'other'}]
      .map(change=>({workspaces:[{...workspace,...change}]}))]) {
    const f=fake({list})
    await f.api.request(start)
    assert.ok(!f.calls.includes('agent.launch'))
  }
})

test('AC-08a outside target untouched, no grant for stale token, PID, path or handle',async()=>{
  for(const patch of [{token:'wrong'},{pid:0},{cwd:'/tmp'},{handle:'mismatch'}]) {
    const f=fake()
    assert.equal(f.invoke({workspaceId:'unrelated'}),undefined)
    assert.ok(f.invoke().deny)
    await f.api.request(start)
    assert.ok(f.invoke().deny)
    f.reply(patch)
    assert.equal(f.writes.length,0)
    await f.api.shutdown()
  }
})

test('AC-08d cancel during launch and late replies never release work',async()=>{
  const f=fake({held:true,early:true})
  const launch=f.api.request(start)
  await new Promise(resolve=>setImmediate(resolve))
  await f.api.request({op:'cancel',attempt:'A'})
  f.release()
  await launch
  f.reply()
  assert.equal(f.writes.length,0)
  assert.ok(f.ended())
  assert.deepEqual(f.closed,['term_01'])
})

test('AC-08a do not release after a workspace identity changes in flight',async()=>{
  const list={workspaces:[workspace]}
  const f=fake({early:true,list,before(){list.workspaces=[{...workspace,id:'replacement'}]}})
  await f.api.request(start)
  assert.equal(f.writes.length,0)
  await f.api.shutdown()
})

test('AC-08d a missing final acknowledgement revokes the socket lease',async t=>{
  t.mock.timers.enable({apis:['setTimeout','setInterval']})
  const f=fake({early:true})
  await f.api.request(start)
  t.mock.timers.tick(4100)
  assert.ok(f.ended())
  assert.equal((await f.api.request({op:'status',attempt:'A'})).status,'ack_timeout')
  await f.api.shutdown()
})

test('AC-08d the disposable terminal must not drop into an interactive shell on unload',async()=>{
  const f=fake()
  await f.api.request(start)
  assert.match(f.result().command,/^exec \/usr\/bin\/sandbox-exec /)
  await f.api.shutdown()
})

test('AC-08b only a registered live round can select the fixed CLI supervisor',async()=>{
  const f=fake({live:true,list:{workspaces:[{...workspace,branch:'orders-0123456789abcdef-A'}]}})
  await f.api.request(start)
  assert.match(f.result().command,/agent_child\.py$/)
  assert.ok(!f.result().command.includes('prompt'))
  await f.api.shutdown()
})

test('AC-08d closed or unknown sessions cannot receive more launch instructions',async()=>{
  const f=fake()
  await f.api.shutdown()
  assert.equal((await f.api.request(start)).status,'idle')
  assert.deepEqual(f.calls,[])
})
