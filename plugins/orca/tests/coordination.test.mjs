import {test} from 'node:test'
import assert from 'node:assert/strict'
import {controller} from '../coordination.mjs'

const start = {op:'start',mode:'late',budget:1,previous:''}
function fixture(bind = async () => ['project','A','B','C']) {
  const jobs = [], views = []
  const service = controller(bind, (message,update) => {
    const job = {message,update,stops:0}
    jobs.push(job)
    return {done:new Promise(resolve => {job.exit=resolve}), stop:()=>job.stops++}
  }, state => views.push(state))
  return {service,jobs,views}
}

test('012 AC-01,02 window retry, reopen, delayed delivery and stale start',async () => {
  const {service,jobs} = fixture()
  const [a,b] = await Promise.all([service.request(start),service.request(start)])
  assert.equal(a.run,b.run)
  assert.equal(jobs.length,1)
  const job = jobs[0]
  assert.deepEqual(job.message.workspace_ids,['project','A','B','C'])
  job.update({...a,seq:4,status:'running'})
  job.update({...a,seq:3,status:'running'})
  assert.equal((await service.request({op:'status'})).seq,4)
  job.update({...a,seq:5,status:'complete'})
  assert.notEqual((await service.request({op:'status'})).status,'complete')
  job.exit(true)
  await Promise.resolve()
  assert.equal((await service.request(start)).status,'complete')
  assert.equal(jobs.length,1)
  const next = await service.request({...start,previous:a.run})
  assert.notEqual(next.run,a.run)
  job.update({...a,seq:6,status:'complete'})
  assert.equal((await service.request({op:'cancel',run:a.run})).run,next.run)
  assert.equal(jobs[1].stops,0)
  jobs[1].exit(false)
  await Promise.resolve()
  assert.equal((await service.request({op:'status'})).status,'unknown')
})

test('012 AC-05,06,07 cancel and unload close only once, ignore late success',async () => {
  const {service,jobs} = fixture()
  const a = await service.request(start)
  await service.request({op:'cancel',run:a.run})
  const stopped = service.close()
  jobs[0].update({...a,status:'complete',seq:6})
  jobs[0].exit(true)
  await stopped
  assert.equal(jobs[0].stops,1)
  assert.notEqual((await service.request({op:'status'})).status,'complete')
})

test('012 AC-01,06 missing binding or cancellation during lookup never launches', async () => {
  const missing = fixture(async()=>null)
  assert.equal((await missing.service.request(start)).status,'unbound')
  assert.equal(missing.jobs.length,0)
  let release
  const {service,jobs} = fixture(()=>new Promise(resolve=>{release=resolve}))
  const pending = service.request(start)
  const {run} = await service.request({op:'status'})
  await service.request({op:'cancel',run})
  release(['p','A','B','C'])
  await pending
  assert.equal(jobs.length,0)
})

test('012 AC-06 lost UI and interrupted coordinator cannot restart an attempt',async()=>{
  const jobs = []
  const service = controller(async()=>['p','A','B','C'],message=>{
    jobs.push(message)
    return {done:Promise.resolve(false),stop(){}}
  },()=>{throw Error('window gone')},'prior')
  const old = await service.request(start)
  assert.equal(old.status,'unknown')
  assert.equal(jobs.length,0)
  const attempt = {...start,previous:old.run}
  await service.request(attempt)
  const latest = await service.request(attempt)
  assert.equal(latest.status,'unknown')
  assert.equal(jobs.length,1)
})
