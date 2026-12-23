import {assert,mockHost,mount,test} from 'orca/testing'
import * as panel from '../run'

test('012 AC-01,06 reattach and cancel the displayed run',async()=>{
  const calls = []
  const requests = {coordination: data => {
    calls.push(data)
    return {run:'abc',status:data.op==='cancel'?'interrupted':'running',seq:calls.length,mode:'early',budget:1}
  }}
  const view = await mount(panel,{host:mockHost({requests})})
  await view.press({text:'取消本轮'})
  assert.deepEqual(calls,[{op:'status'},{op:'cancel',run:'abc'}])
  assert.ok(view.find({text:'已中断'}))
  assert.deepEqual(view.errors,[])
  await view.unmount()
})
