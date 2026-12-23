import test from 'node:test'
import assert from 'node:assert/strict'
import {daily} from '../daily.mjs'

test('013 AC-01/06/07 only workspace.list, refresh reattaches, one run and scoped cancellation',async()=>{
  const rows=['A','B'].map(id=>({id,path:'/tmp/'+id,branch:id,hostId:'local',projectId:'p',kind:'worktree'}))
  const host={call:async method=>{assert.equal(method,'workspace.list');return {workspaces:rows,truncated:false}}}
  let starts=0,stops=0
  const backend=async (message,show)=>{
    if(message.op==='preview') return {digest:'reviewed'}
    if(message.op==='start'){
      starts++
      show({run:message.run,status:'running',seq:1})
      return {stop(){stops++},done:new Promise(()=>{})}
    }
    return {status:'idle'}
  }
  const api=daily(host,()=>{},backend)
  const select={project:'p',pick:{A:'A',B:'B'}}
  await api.request({op:'preview',...select})
  const start={op:'start',...select,digest:'reviewed'}
  const s=await api.request(start)
  assert.equal(s.status,'running')
  await api.request(start)
  assert.equal((await api.request({op:'status'})).run,s.run)
  assert.equal(starts,1)
  await api.request({op:'cancel',run:'other'})
  assert.equal(stops,0)
  await api.request({op:'cancel',run:s.run})
  assert.equal(stops,1)
})

test('013 AC-07 reuses a single host across rounds and refuses stale lists without relaunch',async()=>{
  const rows=['A','B'].map(id=>({id,path:'/tmp/'+id,branch:id,hostId:'local',projectId:'p',kind:'worktree'}))
  let truncated=false,disconnected=false,starts=0,finish
  const host={call:async method=>{
    assert.equal(method,'workspace.list')
    if(disconnected) throw Error('not connected')
    return {truncated,workspaces:rows}
  }}
  const api=daily(host,()=>{},async message=>{
    if(message.op==='preview') return {digest:'checked'}
    starts++
    return {stop(){},done:new Promise(resolve=>{finish=()=>resolve({run:message.run,status:'complete'})})}
  })
  const pick={project:'p',pick:{A:'A',B:'B'}}
  const runs=new Set()
  for(let i=0;i<2;i++){
    await api.request({op:'preview',...pick})
    const response=await api.request({op:'start',...pick,digest:'checked'})
    runs.add(response.run)
    finish()
    await Promise.resolve()
  }
  assert.equal(runs.size,2)
  truncated=true
  assert.equal((await api.request({op:'preview',...pick})).status,'refused')
  disconnected=true
  assert.equal((await api.request({op:'preview',...pick})).status,'refused')
  assert.equal(starts,2)
  await api.close()
})
