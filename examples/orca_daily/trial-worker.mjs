// Offline end-to-end test: only workspace.list is simulated. No GUI or Orca RPC.
import {createInterface} from 'node:readline'
import {strict as assert} from 'node:assert'
import subprocess from 'node:child_process'
import {syncBuiltinESMExports} from 'node:module'

// Only the fixed Python bridge may be spawned during this offline test.
const spawn=subprocess.spawn
subprocess.spawn=(file,args,options)=>{
  assert.equal(file,'/usr/bin/python3')
  assert.equal(args[0],'-IB')
  assert.ok(args[2].includes('examples.orca_daily.host'))
  assert.ok(!options.shell)
  return spawn(file,args,options)
}
syncBuiltinESMExports()
const {daily}=await import('../../plugins/orca/daily.mjs')

const input=createInterface({input:process.stdin})
const iterator=input[Symbol.asyncIterator]()
const {value}=await iterator.next()
const msg=JSON.parse(value)
let last,finished
const terminal=new Promise(resolve=>{finished=resolve})
const controller=daily({call:async op=>{
  assert.equal(op,'workspace.list')
  return msg.host
}},state=>{
  if(state.status==='starting') return
  last=state
  process.stdout.write(JSON.stringify(state)+'\n')
  if(state.status!=='running') finished()
})
const catalog=await controller.request({op:'catalog'})
assert.equal(catalog.profiles[0].project,'demo')
const selection={project:msg.project,pick:msg.pick}
const review=await controller.request({op:'preview',...selection})
assert.equal(review.digest,msg.digest)
if(review.suite==='existing-unittest-v1'){
  const proof=await controller.request({op:'verifyTests',...selection,digest:review.digest})
  assert.ok(proof.verified,proof.reason)
  process.stdout.write(JSON.stringify({testEvidence:proof.proof,retests:proof.retests})+'\n')
}
const response=await controller.request({op:'start',...selection,digest:review.digest})
assert.equal(response.status,'starting')
await terminal
assert.equal((await controller.request({op:'status'})).run,last.run)
await controller.close()
process.stdin.destroy()
