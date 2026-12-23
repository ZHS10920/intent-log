import test from 'node:test'
import assert from 'node:assert/strict'
import {daily} from '../daily.mjs'
import {observer} from '../discovery.mjs'

const rows=['x','y'].map(id=>({id,path:'/tmp/'+id,branch:id,hostId:'local',projectId:'p',kind:'worktree'}))
const host={call:async method=>{
  assert.equal(method,'workspace.list')
  return {workspaces:rows,truncated:false}
}}
const query={op:'discover',ids:['y','x'],project:'p'}
const tick=()=>new Promise(resolve=>setImmediate(resolve))

test('014 AC01/06/07 catalog independent of profiles, no paths, no scan-based start',async()=>{
  let launches=0
  const api=daily(host,()=>{},async m=>{
    if(m.op==='start') launches++
    throw Error('broken config')
  },resolveRows=>observer(resolveRows,()=>({close(){},scan:async m=>({digest:'static',heads:m.host.workspaces.map(w=>w.id)})})))
  const catalog=await api.request({op:'catalog'})
  assert.equal(catalog.workspaces.length,2)
  assert.deepEqual(catalog.profiles,[])
  assert.ok(!JSON.stringify(catalog).includes('/tmp'))
  for(const bad of [{ids:['x','x']},{path:'x'},{project:'other'},{ids:['x']},{command:'true'}])
    assert.equal((await api.request({...query,...bad})).status,'refused')
  assert.deepEqual((await api.request(query)).heads,['x','y'])
  assert.equal((await api.request({op:'start',project:'p',pick:{A:'x',B:'y'},digest:'static'})).reason,'preview_expired')
  assert.equal(launches,0)
  await api.close()
})

test('014 AC05 late results, cancellation, lease and host loss',async()=>{
  const pending=[],delays=[]
  let closed=0,lost=false
  const manager=observer(async()=>{if(lost) throw Error();return rows},
    ()=>({scan:m=>new Promise(resolve=>pending.push({m,resolve})),close(){closed++}}),
    async ms=>{delays.push(ms)})
  const first=manager.request(query)
  await tick()
  const second=manager.request(query)
  await tick()
  pending[1].resolve({digest:'new'})
  assert.equal((await second).digest,'new')
  pending[0].resolve({digest:'old'})
  assert.equal((await first).status,'refused')
  const controller=new AbortController()
  const next=manager.request({...query,op:'observe'},controller.signal)
  await tick()
  assert.equal(pending[2].m.probe,true)
  assert.deepEqual(delays,[10000])
  controller.abort()
  pending[2].resolve({digest:'stale'})
  assert.equal((await next).status,'refused')
  const last=manager.request(query)
  await tick()
  lost=true
  pending[3].resolve({digest:'lost'})
  assert.equal((await last).status,'refused')
  assert.equal(closed,3)
  manager.close()
})

test('014 AC05 release on idle, timeout, switched project and changed binding',async()=>{
  let closed=0,binding=rows,slow=false
  const manager=observer(async()=>binding,()=>{
    let resolve
    return {scan(){
      if(!slow) return Promise.resolve({digest:'fresh'})
      return new Promise(done=>{resolve=done})
    },close(){closed++;resolve?.({digest:'late'})}}
  },async()=>{},10,10)
  await manager.request(query)
  await new Promise(resolve=>setTimeout(resolve,30))
  assert.equal(closed,1)
  slow=true
  assert.equal((await manager.request(query)).reason,'timeout')
  const first=manager.request(query)
  await tick()
  slow=false
  assert.equal((await manager.request({...query,project:'new'})).digest,'fresh')
  assert.equal((await first).reason,'cancelled')
  manager.close()
  assert.equal(closed,4)
  const drift=observer(async()=>{const old=binding;binding=[];return old},
    ()=>({scan:async()=>({digest:'stale'}),close(){}}))
  assert.equal((await drift.request(query)).status,'refused')
  drift.close()
})

test('014 AC05 a completed request can drop the idle cache on unmount',async()=>{
  let released=0
  const manager=observer(async()=>rows,()=>({close(){released++},scan:async()=>({digest:'current'})}))
  await manager.request(query)
  manager.release('stale')
  assert.equal(released,0)
  manager.release('current')
  assert.equal(released,1)
  manager.close()
})

test('014 AC06 local path IDs stay inside the worker',async()=>{
  const home=process.env.HOME
  const projectId=home+'/source'
  const workspaces=rows.map(row=>({...row,projectId,id:projectId+'/'+row.id,project:projectId}))
  const api=daily({call:async()=>({workspaces,truncated:false})},()=>{},
    async()=>({profiles:[{project:projectId,base:'a'.repeat(40)}]}))
  const catalog=await api.request({op:'catalog'})
  assert.equal(catalog.profiles[0].project,catalog.workspaces[0].projectId)
  assert.ok(!JSON.stringify(catalog).includes(home+'/'))
  await api.close()
})

test('014 AC12 preview is not test permission or a start token',async()=>{
  const api=daily(host,()=>{},async m=>({digest:'preview',suite:'existing-unittest-v1',verified:m.op==='verifyTests'}))
  const pick={project:'p',pick:{A:'x',B:'y'}}
  await api.request({op:'preview',...pick})
  assert.equal((await api.request({op:'start',...pick,digest:'preview'})).status,'refused')
  assert.equal((await api.request({op:'verifyTests',...pick,digest:'other'})).status,'refused')
  await api.close()
})
