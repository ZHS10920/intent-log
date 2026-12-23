// 014. One live reader per worker. No terminal, project executable or coordinator.
import {spawn} from 'node:child_process'
import {homedir} from 'node:os'
import {setTimeout as wait} from 'node:timers/promises'
import {fileURLToPath} from 'node:url'

const root=fileURLToPath(new URL('../../',import.meta.url))
const refused=reason=>({status:'refused',reason})

export function reader(){
  const proc=spawn('/usr/bin/python3',['-IB','-c',
    "import sys,runpy;sys.path.insert(0,sys.argv[1]);runpy.run_module('examples.orca_daily.discover',run_name='__main__')",root],
    {cwd:root,detached:true,stdio:['pipe','pipe','ignore'],
     env:{PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8',HOME:homedir()}})
  let pending,buffer='',closed=false
  function close(){
    if(closed) return
    closed=true
    if(proc.pid && proc.exitCode===null && !proc.signalCode){
      try {process.kill(-proc.pid,'SIGKILL')} catch {proc.kill('SIGKILL')}
    }
    pending?.(refused('reader_lost'))
    pending=null
  }
  proc.on('error',close)
  proc.on('close',close)
  proc.stdin.on('error',close)
  proc.stdout.setEncoding('utf8')
  proc.stdout.on('data',part=>{
    buffer+=part
    if(!pending || buffer.length>65536) return close()
    if(!buffer.endsWith('\n')) return
    try {
      const result=JSON.parse(buffer)
      buffer=''
      pending(result)
      pending=null
    } catch {close()}
  })
  return {close,scan(message){
    if(closed || pending) return Promise.resolve(refused('reader_lost'))
    return new Promise(resolve=>{
      pending=resolve
      proc.stdin.write(JSON.stringify(message)+'\n')
    })
  }}
}

export function observer(resolveRows,open=reader,sleep=wait,leaseMs=30000,deadlineMs=15000){
  let current,child,lease,selection,cached
  function release(){
    clearTimeout(lease)
    child?.close()
    child=null
    cached=null
    selection=null
  }
  function close(){
    current?.abort()
    release()
  }
  async function request(data,signal){
    const {project,ids,op}=data
    if(Object.keys(data).sort().join()!=='ids,op,project' || !Array.isArray(ids) ||
       ![2,3].includes(ids.length) || new Set(ids).size!==ids.length ||
       ![project,...ids].every(v=>typeof v==='string' && v.length>0 && v.length<=1024))
      return refused('binding')
    const sorted=[...ids].sort()
    const key=JSON.stringify([project,sorted])
    if(current || selection!==key) close()
    const job=current=new AbortController()
    const cancel=()=>job.abort()
    signal?.addEventListener('abort',cancel,{once:true})
    job.signal.addEventListener('abort',release,{once:true})
    let timer,expired=false
    try {
      signal?.throwIfAborted()
      if(op==='observe') await sleep(10000,undefined,{signal:job.signal})
      job.signal.throwIfAborted()
      timer=setTimeout(()=>{expired=true;cancel()},deadlineMs)
      const rows=await resolveRows(project,sorted,job.signal)
      job.signal.throwIfAborted()
      clearTimeout(lease)
      selection=key
      child??=open()
      const result=await child.scan({project:rows[0].projectId,host:{truncated:false,workspaces:rows},probe:op==='observe'})
      job.signal.throwIfAborted()
      const fresh=await resolveRows(project,sorted,job.signal)
      job.signal.throwIfAborted()
      if(JSON.stringify(rows)!==JSON.stringify(fresh)) throw Error('binding')
      if(result.status==='refused') release()
      else {
        cached=result.digest
        lease=setTimeout(release,Math.min(leaseMs,29000))
        lease.unref()
      }
      return result
    } catch {
      if(current===job) release()
      return refused(expired?'timeout':job.signal.aborted?'cancelled':'binding')
    } finally {
      clearTimeout(timer)
      signal?.removeEventListener('abort',cancel)
      if(current===job) current=null
    }
  }
  return {request,close,release(digest){
    if(!current && digest && digest===cached) release()
  }}
}
