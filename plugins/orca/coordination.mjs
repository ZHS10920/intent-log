import {spawn} from 'node:child_process'
import {randomBytes} from 'node:crypto'
import {readdirSync} from 'node:fs'
import {join} from 'node:path'

export function lastRun(root) {
  try {
    return readdirSync(join(root,'artifacts/orca-012-runs'))
      .filter(name => /^\d{13}-[a-f0-9]{16}$/.test(name)).sort().pop() || ''
  } catch { return '' }
}

export function launch(root, message, update) {
  const child = spawn('/usr/bin/python3',['-I','-B','-c',
    "import sys;sys.path.insert(0,sys.argv[1]);from runpy import run_module;run_module('examples.orca_session',run_name='__main__')",
    root], {cwd:root,env:{PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8'},stdio:['pipe','pipe','ignore']})
  let buffer = '', kill, failed = false
  const stop = () => {
    if (kill) return
    child.stdin.end()
    kill = setTimeout(() => child.kill('SIGKILL'),1400)
  }
  const deadline = setTimeout(stop,125000)
  const fail = () => { failed=true; stop() }
  const done = new Promise(resolve => {
    child.on('error',fail)
    child.stdin.on('error',fail)
    child.stdout.on('error',fail)
    child.stdout.setEncoding('utf8')
    child.stdout.on('data',chunk => {
      if (failed) return
      buffer += chunk
      const lines = buffer.split('\n')
      buffer = lines.pop()
      if (buffer.length>8192) return fail()
      for (const line of lines) {
        if (line.length>8192) return fail()
        try { update(JSON.parse(line)) } catch { return fail() }
      }
    })
    child.once('close',code => {
      clearTimeout(deadline)
      clearTimeout(kill)
      resolve(!failed && !buffer && code===0)
    })
  })
  child.stdin.write(JSON.stringify(message)+'\n')
  return {done,stop}
}

const terminal = ['complete','incomplete','interrupted']
export function controller(bind, spawnRun, notify, last='') {
  let state = {run:last,status:last?'unknown':'idle',seq:0,revision:Date.now()*1000}
  let active, closed = false, revision = state.revision
  function show(next) {
    state = {...next,revision:++revision}
    // A closed panel cannot stop the coordinator or prevent its shutdown.
    try { notify(state) } catch { /* status remains queryable */ }
    return state
  }
  function cancel() {
    if (!active || active.cancelled) return
    active.cancelled = true
    show({...state,status:'stopping'})
    active.child?.stop()
  }
  async function request(data) {
    if (data?.op==='cancel' && data.run===state.run) cancel()
    // Compare the panel's previously observed run, including after completion.
    if (data?.op!=='start' || closed || active || data.previous!==state.run) return state
    if (!['late','early','compatible','invalid'].includes(data.mode) || ![0,1].includes(data.budget))
      throw Error('invalid settings')
    const run = Date.now()+'-'+randomBytes(8).toString('hex')
    const job = active = {run}
    const {mode,budget} = data
    show({run,mode,budget,seq:0,status:'starting'})
    try {
      const workspace_ids = await bind()
      if (job.cancelled || !workspace_ids) {
        active = null
        return show({...state,status:job.cancelled?'interrupted':'unbound'})
      }
      job.child = spawnRun({run,mode,budget,workspace_ids}, next => {
        if (active!==job || next.run!==run || next.seq<=state.seq || job.end) return
        if (terminal.includes(next.status)) job.end = next
        else if (!job.cancelled) show(next)
      })
      job.finished = job.child.done.then(ok => {
        active = null
        if (ok && job.end && (!job.cancelled || job.end.status==='interrupted')) show(job.end)
        else show({...state,status:'unknown'})
      })
    } catch {
      active = null
      show({...state,status:'unknown'})
    }
    return state
  }
  return {request, close() { closed=true; cancel(); return active?.finished }}
}
