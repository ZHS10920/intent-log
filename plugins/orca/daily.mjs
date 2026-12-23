// Spec 013 and 014. Agent sessions and terminals belong to the user.
import {observer} from './discovery.mjs'
import {spawn} from 'node:child_process'
import {randomBytes,createHash} from 'node:crypto'
import {homedir} from 'node:os'
import {fileURLToPath} from 'node:url'
import {createInterface} from 'node:readline'

const root=fileURLToPath(new URL('../../',import.meta.url))
const terminal=new Set(['unknown','complete','interrupted','incomplete','refused'])

export function backend(message,show) {
  const active=message.op==='start'
  const proc=spawn('/usr/bin/python3',['-IB','-c',
    "import sys,runpy;sys.path.insert(0,sys.argv[1]);runpy.run_module('examples.orca_daily.host',run_name='__main__')",root],
    {cwd:root,stdio:['pipe','pipe','ignore'],env:{PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8',HOME:homedir()}})
  let reply,failed=false
  const stop=()=>{if(!proc.stdin.writableEnded) proc.stdin.end('cancel\n')}
  const timeout=active?null:setTimeout(()=>proc.kill(),20000)
  proc.stdin.on('error',()=>{failed=true})
  const lines=createInterface({input:proc.stdout})
  lines.on('line',line=>{
    try {
      if(line.length>65536) throw Error('size')
      reply=JSON.parse(line)
      if(active && !terminal.has(reply.status)) show(reply)
    } catch {failed=true;stop()}
  })
  const done=new Promise(resolve=>{
    proc.on('error',()=>{failed=true})
    proc.once('close',code=>{
      clearTimeout(timeout)
      resolve(!failed && code===0 && reply?reply:{status:'unknown',reason:'worker_lost'})
    })
  })
  proc.stdin.write(JSON.stringify(message)+'\n')
  if(!active) {proc.stdin.end();return done}
  return {stop,done,ping(){if(!proc.stdin.writableEnded) proc.stdin.write('ping\n')}}
}

// Host identifiers can contain a checkout path. Only expose opaque IDs.
function handle(id){
  return id?.includes(homedir())?'local-'+createHash('sha256').update(id).digest('hex'):id
}
function matching(rows,pick,project){
  if(rows.truncated!==false || !pick || !pick.A || !pick.B ||
      !['AB','ABC'].includes(Object.keys(pick).sort().join('')) ||
      new Set(Object.values(pick)).size!==Object.keys(pick).length) throw Error('binding')
  return Object.values(pick).map(id=>{
    const found=rows.workspaces.filter(w=>handle(w.id)===id)
    const [w]=found
    if(found.length!==1 || w.kind!=='worktree' || w.hostId!=='local' || !w.branch ||
       handle(w.projectId)!==project || rows.workspaces.filter(x=>x.path===w.path).length!==1)
      throw Error('binding')
    return {id,projectId:w.projectId,kind:w.kind,path:w.path,branch:w.branch,hostId:w.hostId}
  })
}

export function daily(host,notify,runPython=backend,makeObserver=observer){
  let active,closed=false,state,preview,permission,proof
  const list=()=>host.call('workspace.list',{},{signal:AbortSignal.timeout(6000)})
  const scans=makeObserver(async(project,ids,signal)=>{
    const rows=await host.call('workspace.list',{},{signal})
    return matching(rows,Object.fromEntries(ids.map((id,i)=>['ABC'[i],id])),project)
  })
  function show(next){
    state=next
    try {notify(state)} catch { /* a closed panel does not cancel the run */ }
    return state
  }
  function stop(job){
    if(job.stopped) return
    job.stopped=true
    clearTimeout(job.timer)
    job.child?.stop()
    show({...state,status:'stopping'})
  }
  async function verify(job,rows){
    if(active!==job || job.stopped || !job.child.ping) return
    try {
      const fresh=matching(await list(),job.pick,job.project)
      if(JSON.stringify(fresh)!==JSON.stringify(rows)) return stop(job)
      if(active!==job || job.stopped) return
      job.child.ping()
      job.timer=setTimeout(()=>verify(job,rows),3500)
      job.timer.unref()
    } catch { if(active===job) stop(job) }
  }
  async function request(data,signal){
    const {op,pick,project}=data || {}
    if(op==='cancel' && active && active.run===data.run) stop(active)
    if(active || closed || op==='cancel') return state || {status:'idle'}
    try {
      if(op==='release'){scans.release(data.digest);return {status:'idle'}}
      if(op==='discover' || op==='observe'){
        preview=permission=proof=null
        return scans.request(data,signal)
      }
      if(op==='status'){
        const previous=state || await runPython({op:'status'})
        return state || previous
      }
      if(op==='catalog'){
        const rows=await list()
        if(rows.truncated!==false) throw Error('binding')
        let profiles=[]
        try {
          const config=await runPython({op:'catalog'})
          profiles=config.profiles.filter(p=>rows.workspaces.some(w=>w.projectId===p.project) &&
            /^[a-f0-9]{40}([a-f0-9]{24})?$/.test(p.base)).map(p=>({project:handle(p.project),base:p.base,suite:p.suite==='existing-unittest-v1'?p.suite:undefined}))
        } catch { /* Read-only inspection needs no registered suite. */ }
        return {profiles,workspaces:rows.workspaces.filter(w=>w.kind==='worktree' &&
          w.hostId==='local' && w.projectId && w.branch).map(w=>({
            id:handle(w.id),branch:w.branch.replaceAll(homedir(),'~'),projectId:handle(w.projectId),
            project:w.project?.includes(homedir())?'本地项目':w.project || handle(w.projectId)}))}
      }
      if(!['preview','verifyTests','start'].includes(op)) throw Error('invalid')
      scans.close()
      const rows=matching(await list(),pick,project)
      if(active || closed) return state
      const message={op,pick,project:rows[0].projectId,host:{workspaces:rows,truncated:false}}
      if(op==='preview'){
        preview=permission=proof=null
        const result=await runPython(message)
        if(result.suite==='existing-unittest-v1') permission=result.digest
        else if(result.digest) preview=result.digest
        return result
      }
      if(op==='verifyTests'){
        if(!permission || permission!==data.digest) return {status:'refused',reason:'preview_expired'}
        permission=null
        const result=await runPython({...message,digest:data.digest})
        if(result.verified && result.proof && result.digest===data.digest){
          preview=result.digest
          proof=result.proof
        }
        return result
      }
      if(!preview || preview!==data.digest) return {status:'refused',reason:'preview_expired'}
      message.proof=proof
      preview=proof=permission=null
      const run=randomBytes(8).toString('hex')
      const job=active={run,pick,project}
      show({run,status:'starting',seq:0})
      job.child=await runPython({...message,digest:data.digest,run},next=>{
        if(active===job && !job.stopped && next.run===run && next.seq>state.seq) show(next)
      })
      if(job.stopped) job.child.stop()
      else void verify(job,rows)
      job.done=job.child.done.then(last=>{
        clearTimeout(job.timer)
        if(active!==job) return
        active=null
        const ok=terminal.has(last.status) && (last.run===run || last.status==='refused') &&
          !(job.stopped && last.status==='complete')
        show(ok?{...last,run}:{...state,status:'unknown'})
      })
      return state
    } catch {
      if(active && !active.child) active=null
      return {status:'refused',reason:'binding'}
    }
  }
  return {request,close(){closed=true;scans.close();if(active) stop(active);return active?.done}}
}
