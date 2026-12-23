import {assert,mockHost,mount,test} from 'orca/testing'
import * as panel from '../live'

test('AC-08d reopening the panel only queries the session, cancel is run-bound',async()=>{
  const calls=[]
  const host=mockHost({requests:{ordersLab:data=>{
    calls.push(data)
    return {run:'abc',status:data.op==='cancel'?'unknown':'running',lines:['A · 已退出']}
  }}})
  const first=await mount(panel,{host})
  await first.unmount()
  const second=await mount(panel,{host})
  await second.press({text:'停止本轮'})
  assert.deepEqual(calls.map(x=>x.op),['status','status','cancel'])
  assert.equal(calls[2].run,'abc')
  assert.ok(second.find({text:'待核查'}))
  assert.deepEqual(second.errors,[])
  await second.unmount()
})
