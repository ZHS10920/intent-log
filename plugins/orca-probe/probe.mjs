// Spec 012. Disposable experimental profiles only.
import {createHash,randomBytes} from 'node:crypto'

export const plans = {
  A:['Orders','orders-seed'], B:['Client','seed-B'], C:['Format','seed-C'],
  B2:['Repair','probe-repair']
}
const valid = id => typeof id==='string' && id.length>0 && id.length<=512
const pause = ms => new Promise(resolve=>setTimeout(resolve,ms))

export function probe(host,root,project,verify,live=null) {
  const prefix='orders-'+live?.run+'-'
  const targetsForRun=live ? {
    A:['Orders',prefix+'A'], B:['Client',prefix+'B'], C:['Format',prefix+'C'],
    B2:[prefix+'B-repair',prefix+'B-repair']
  } : plans
  const jobs=new Map(), targets=new Map()
  let stopped=false
  for (const [attempt,[folder]] of Object.entries(targetsForRun))
    targets.set(project+'::'+root+'/sample/'+folder,attempt)

  function stop(job, status) {
    if (job.stopped) return
    job.stopped=true
    clearTimeout(job.deadline)
    clearTimeout(job.ackTimer)
    clearInterval(job.pulse)
    job.view.status=status
    job.wire?.end()
  }

  function hook(event,next) {
    const attempt=targets.get(event.workspaceId)
    if (!attempt) return
    const job=jobs.get(attempt)
    if (stopped || !job?.waiting || job.stopped || job.view.hook ||
        event.workspaceKind!=='worktree' || event.agent!=='aider' || !valid(event.terminalId))
      return {deny:'No matching probe launch'}
    job.view.hook=event.terminalId
    job.view.hookWorkspace=event.workspaceId
    return next({...event,env:{...event.env,INTENT_PROBE:job.token},
      command:live
        ? 'exec /Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/Resources/Python.app/Contents/MacOS/Python -I -B '+root+'/agent_child.py'
        : 'exec /usr/bin/sandbox-exec -f '+root+'/probe.sb /Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/Resources/Python.app/Contents/MacOS/Python -I -B '+root+'/child.py'})
  }

  function match(job) {
    const v=job.view
    if (job.stopped || !job.listed || !job.wire) return
    if (v.host!==v.hook || v.process!==v.host || v.cwd!==job.path)
      return stop(job,'mismatch')
    clearTimeout(job.deadline)
    v.status='matched'
    job.wire.write('grant\n')
    job.ackTimer=setTimeout(()=>stop(job,'ack_timeout'),3500)
    job.ackTimer.unref()
    job.pulse=setInterval(()=>job.wire.write('lease\n'),500)
    job.pulse.unref()
    job.deadline=setTimeout(()=>stop(job,'expired'),live ? 210000 : 60000)
    job.deadline.unref()
  }

  function receive(message,wire) {
    const job=[...jobs.values()].find(j=>j.token===message?.token)
    if (!job || job.stopped || job.wire || !job.view.hook || message.v!==1 ||
        !Number.isSafeInteger(message.pid) || message.pid<=1 || !valid(message.handle) ||
        message.cwd!==job.path) {
      wire.end()
      return
    }
    job.wire=wire
    Object.assign(job.view,{pid:message.pid,process:message.handle,cwd:message.cwd})
    wire.once?.('close',()=>stop(job,'disconnected'))
    match(job)
    return () => {
      clearTimeout(job.ackTimer)
      if (!job.stopped && job.view.status==='matched') job.view.ack=true
    }
  }

  async function listed(v) {
    const list=await host.call('terminal.list',{workspaceId:v.workspace})
    if (list.truncated!==false) throw Error('truncated')
    return list.terminals.some(t=>t.id===v.host)
  }

  async function close(job) {
    const v=job.view
    if (!v.host || v.host!==v.hook || job.closing) return job.closing
    job.closing=(async()=>{
      try {
        if (await listed(v)) await host.call('terminal.close',{terminalId:v.host})
        for (let i=0;i<20;i++) {
          if (!await listed(v)) { v.closed=true; return }
          await pause(100)
        }
      } catch { /* Unknown cleanup must not look like confirmed exit. */ }
      v.closed=false
    })()
    return job.closing
  }

  async function resolveWorkspace(job) {
    const list=await host.call('workspace.list',{})
    const rows=list.workspaces.filter(w=>w.path===job.path)
    const [w]=rows
    if (list.truncated!==false || rows.length!==1 || w.kind!=='worktree' || !valid(w.id)
        || w.hostId!=='local' || w.projectId!==project || w.branch!==job.branch
        || list.workspaces.filter(r=>r.id===w.id).length!==1) return null
    return w.id
  }

  async function launch(job) {
    const v=job.view
    try {
      const id=await resolveWorkspace(job)
      if (!id || job.stopped ||
          !verify(job.path,job.branch,v.attempt)) return stop(job,'unbound')
      targets.set(id,v.attempt)
      v.workspace=id
      job.waiting=true
      const result=await host.call('agent.launch',{workspaceId:id,agent:'aider'})
      job.waiting=false
      v.host=result.terminalId
      if (!valid(v.host) || v.hook!==v.host) return stop(job,'unmatched_host')
      if (job.stopped) return await close(job)
      if (!await listed(v)) return stop(job,'unlisted')
      if (await resolveWorkspace(job)!==id) return stop(job,'changed')
      job.listed=true
      match(job)
    } catch { stop(job,'unknown') }
  }

  async function request(data) {
    const {op,attempt}=data || {}
    if (!Object.hasOwn(targetsForRun,attempt) || Object.keys(data).length!==2) throw Error('invalid request')
    if (op==='available') {
      const [name,branch]=targetsForRun[attempt]
      return {available:Boolean(await resolveWorkspace({path:root+'/sample/'+name,branch}))}
    }
    let job=jobs.get(attempt)
    if (!job && op==='launch' && !stopped) {
      const [name,branch]=targetsForRun[attempt]
      job={path:root+'/sample/'+name,branch,token:randomBytes(24).toString('hex'),
        view:{attempt,status:'waiting',ack:false}}
      if (live) job.view.challenge=createHash('sha256').update(job.token).digest('hex')
      jobs.set(attempt,job)
      job.deadline=setTimeout(()=>stop(job,'timeout'),20000)
      job.deadline.unref()
      await launch(job)
    }
    if (!job) return {attempt,status:'idle'}
    if (op==='cancel' || op==='finish') {
      stop(job,op==='cancel'?'cancelled':'finished')
      await close(job)
    } else if (op==='expire') {
      // Fault injection: stop heartbeats without closing the control socket.
      clearInterval(job.pulse)
    } else if (op==='disconnect') {
      job.wire?.destroy()
    }
    return {...job.view}
  }

  async function shutdown() {
    stopped=true
    for (const job of jobs.values()) stop(job,'unloaded')
    await Promise.all([...jobs.values()].map(close))
  }
  return {request,hook,receive,shutdown}
}
