import {assert,mockHost,mount,test} from 'orca/testing'
import * as panel from '../daily-panel'

test('013 AC-06 closing and reopening does not start or stop a session',async()=>{
  const calls=[]
  const host=mockHost({requests:{daily:d=>{
    calls.push(d)
    return {run:'abc',status:'running',seq:5,roles:{B:'待领取'},repairs:1}
  }}})
  const first=await mount(panel,{host})
  await first.unmount()
  const view=await mount(panel,{host})
  await view.press({text:'停止协作'})
  assert.deepEqual(calls.map(d=>d.op),['status','status','cancel'])
  assert.equal(calls[2].run,'abc')
  assert.deepEqual(view.errors,[])
  await view.unmount()
})

test('013 AC-01 review binds exactly the selected pair and the displayed baseline',async()=>{
  const calls=[]
  const host=mockHost({requests:{daily:d=>{
    calls.push(d)
    if(d.op==='catalog') return {profiles:[{project:'p',base:'12345'}],
      workspaces:['a','b'].map(id=>({id,branch:'task-'+id,projectId:'p',project:'Test'}))}
    if(d.op==='preview') return {heads:{A:'sha1',B:'sha2'},paths:{A:['a.py'],B:['b.py']},
      suite:'projection-v1',digest:'digest'}
    return {status:'idle'}
  }}})
  const view=await mount(panel,{host})
  assert.deepEqual(view.errors,[])
  assert.deepEqual(view.refusals,[])
  assert.deepEqual(calls.map(d=>d.op),['status','catalog'])
  await view.select({label:'A · 库接口'},'a')
  await view.select({label:'B · 调用方'},'b')
  await view.press({text:'预览协作范围'})
  await view.press({text:'确认并开始'})
  assert.deepEqual(calls[3],{op:'start',project:'p',pick:{A:'a',B:'b'},digest:'digest'})
  assert.deepEqual(view.errors,[])
  assert.deepEqual(view.refusals,[])
  await view.unmount()
})

test('014 AC01/08 no profile, select workspaces, review without starting',async()=>{
  const calls=[]
  const host=mockHost({requests:{daily:d=>{
    calls.push(d)
    if(d.op==='catalog') return {profiles:[],workspaces:['a','b'].map(id=>({id,branch:id,projectId:'p',project:'Test'}))}
    if(d.op==='discover') return {status:'findings',digest:'scan',counts:{failed:1,rules:1},rules:[
      {path:'shop.py',line:4,scope:'go',provider:'a',caller:'b',definition:'lib.py',defined:3,
        symbol:'lib.send',matrix:'1110',checks:['ok','ok','ok','unexpected_keyword:code'],cause:'combination'}]}
    return {status:'idle'}
  }}})
  const view=await mount(panel,{host})
  await view.press({text:'选择 · b'})
  await view.press({text:'选择 · a'})
  await view.press({text:'检查依赖'})
  await view.press({text:'查看检查明细'})
  assert.deepEqual(calls[2],{op:'discover',project:'p',ids:['b','a']})
  assert.equal(calls.length,3)
  assert.deepEqual(view.errors,[])
  assert.deepEqual(view.refusals,[])
  await view.unmount()
})

test('014 AC07 inferred mapping enters preview only, confirmation uses formal digest',async()=>{
  const calls=[]
  const host=mockHost({requests:{daily:d=>{
    calls.push(d)
    if(d.op==='catalog') return {profiles:[{project:'p',base:'12345'}],
      workspaces:['a','b'].map(id=>({id,branch:id,projectId:'p',project:'Test'}))}
    if(d.op==='discover') return {status:'matched',digest:'scan',pick:{A:'b',B:'a'}}
    if(d.op==='preview') return {digest:'formal',heads:{A:'sha1',B:'sha2'},paths:{A:[],B:[]}}
    return {status:'idle'}
  }}})
  const view=await mount(panel,{host})
  await view.press({text:'选择 · b'})
  await view.press({text:'选择 · a'})
  await view.press({text:'检查依赖'})
  await view.press({text:'预览正式协作'})
  assert.deepEqual(calls.map(d=>d.op),['status','catalog','discover','release','preview'])
  await view.press({text:'确认并开始'})
  assert.deepEqual(calls[5],{op:'start',project:'p',pick:{A:'b',B:'a'},digest:'formal'})
  assert.deepEqual(view.errors,[])
  await view.unmount()
})

test('014 AC05 observe expires the old snapshot, rescans once and stops on loss',async()=>{
  const calls=[]
  let probes=0
  const host=mockHost({requests:{daily:d=>{
    calls.push(d.op)
    if(d.op==='catalog') return {profiles:[],workspaces:['x','y'].map(id=>({id,branch:id,projectId:'p',project:'Test'}))}
    if(d.op==='discover') return {status:'matched',digest:probes?'fresh':'initial'}
    if(d.op==='observe') return ++probes===1?{status:'changed'}:{status:'refused',reason:'host_lost'}
    return {status:'idle'}
  }}})
  const view=await mount(panel,{host})
  for(const text of ['选择 · x','选择 · y','检查依赖','跟踪新提交']) await view.press({text})
  assert.deepEqual(calls,['status','catalog','discover','observe','discover','observe'])
  assert.deepEqual(view.errors,[])
  await view.unmount()
})

test('014 AC12 existing unittest requires a scoped execution before start',async()=>{
  const ops=[]
  const host=mockHost({requests:{daily:d=>{
    ops.push(d.op)
    if(d.op==='catalog') return {profiles:[{project:'p',base:'abc',suite:'existing-unittest-v1'}],
      workspaces:['a','b','c'].map(id=>({id,branch:id,projectId:'p',project:'sample'}))}
    if(d.op==='preview'||d.op==='verifyTests') return {suite:'existing-unittest-v1',digest:'v',
      testCount:399,verified:d.op==='verifyTests',heads:{A:'a',B:'b',C:'c'}}
    return {status:'idle'}
  }}})
  const view=await mount(panel,{host})
  await view.select({label:'A · 库接口'},'a')
  await view.select({label:'B · 调用方'},'b')
  await view.select({label:'C · 独立任务'},'c')
  await view.press({text:'预览已有测试'})
  await view.press({text:'允许本轮隔离测试'})
  assert.deepEqual(ops,['status','catalog','preview','verifyTests'])
  await view.press({text:'确认并开始'})
  assert.equal(ops[4],'start')
  assert.deepEqual(view.errors,[])
  await view.unmount()
})

test('014 AC22 shows only the verified repair reason',async()=>{
  const own='自身缺陷 · B 在新旧接口下均失败，已安排原会话修复一次。'
  const conflict='依赖冲突 · B 在旧接口下通过，仅组合后失败，已安排原会话修复一次。'
  for(const [repairKind,expected,absent] of [
    ['own_defect',own,conflict],['combination_only',conflict,own]
  ]){
    const host=mockHost({requests:{daily:{run:'active',status:'running',seq:22,roles:{B:'已领取修复'},
      repairs:1,repairKind,basisPassed:repairKind==='combination_only'}}})
    const view=await mount(panel,{host})
    assert.ok(view.find({text:expected}))
    assert.ok(!view.find({text:absent}))
    await view.unmount()
  }
})

test('014 AC22 mixed failures are not a repair ticket',async()=>{
  const host=mockHost({requests:{daily:{run:'mixed',status:'interrupted',seq:26,
    reason:'mixed_failure',repairs:0,roles:{B:'检查失败'}}}})
  const view=await mount(panel,{host})
  assert.ok(view.find({text:'混合失败 · B 在新旧接口下的失败项不同，未自动派修。'}))
  await view.unmount()
})
