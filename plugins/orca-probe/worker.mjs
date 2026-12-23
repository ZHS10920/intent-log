import {createServer} from 'node:net'
import {execFileSync} from 'node:child_process'
import {readFileSync,realpathSync,statSync,writeFileSync} from 'node:fs'
import {dirname} from 'node:path'
import {probe} from './probe.mjs'

let service,server

function checkProfile() {
  const profile=process.env.ORCA_USER_DATA_PATH || ''
  if (!/^\/private\/tmp\/intent-d05-[a-z0-9_]{8}\/profile$/.test(profile))
    throw Error('Dedicated probe profile required')
  const root=dirname(profile)
  if (process.env.HOME!==root+'/home' || realpathSync(root)!==root ||
      (statSync(root).mode & 0o077) || !readFileSync(root+'/fallback','utf8').startsWith('inert\n'))
    throw Error('Offline preflight required')
  return root
}

function verify(root,path,branch,baseline) {
  const git=(...args)=>execFileSync('/usr/bin/git',args,{cwd:path,encoding:'utf8',timeout:2000,
    env:{PATH:'/usr/bin:/bin',GIT_CONFIG_GLOBAL:'/dev/null',GIT_CONFIG_NOSYSTEM:'1',
      GIT_OPTIONAL_LOCKS:'0',GIT_ALLOW_PROTOCOL:'',GIT_NO_LAZY_FETCH:'1'}}).trim()
  return realpathSync(path)===path && git('rev-parse','--show-toplevel')===path &&
    git('rev-parse','--path-format=absolute','--git-common-dir')===root+'/sample/Orders/.git' &&
    git('symbolic-ref','--short','HEAD')===branch &&
    git('rev-parse','HEAD')===readFileSync(baseline,'utf8').trim() &&
    !git('status','--porcelain','--ignored')
}

function accept(wire,dropAck) {
  let buffer='',ack
  wire.on('error',()=>wire.destroy())
  wire.setTimeout(5000,()=>wire.destroy())
  wire.setEncoding('utf8')
  wire.on('data',chunk=>{
    buffer+=chunk
    if (buffer.length>2048) return wire.destroy()
    if (!buffer.endsWith('\n')) return
    if (ack) {
      if (buffer!=='ack\n') return wire.destroy()
      if (!dropAck) ack()
      wire.setTimeout(0)
      wire.removeAllListeners('data')
      return
    }
    try { ack=service.receive(JSON.parse(buffer),wire) }
    catch { wire.destroy() }
    buffer=''
  })
}

export default async function activate(orca) {
  const root=checkProfile()
  const {project,run,expires,attempts,scenario}=JSON.parse(readFileSync(root+'/round.json','utf8'))
  if (!/^[a-f0-9]{16}$/.test(run) || !/^[a-f0-9-]{36}$/.test(project) ||
      !Number.isSafeInteger(expires) || expires<Date.now()) throw Error('Expired round')
  const live=scenario==='claude' && {run}
  if (live && (!statSync(root+'/agent.sock').isSocket() ||
      realpathSync(root+'/agent_child.py')!==root+'/agent_child.py')) throw Error('Missing supervisor')
  const allowed=(path,branch,attempt)=>{
    if (Date.now()>expires || !attempts.includes(attempt) || !verify(root,path,branch,
        live ? root+'/'+run+'-'+attempt+'.base' : root+'/sample/seed')) return false
    // A worker restart or lost answer cannot reissue a one-shot launch.
    writeFileSync(root+'/'+run+'-'+attempt,'claimed',{flag:'wx',mode:0o600})
    return true
  }
  orca.panels.handle('ordersLab',data=>{
    if (!live && scenario!=='report') return {run,status:'idle',lines:[]}
    if (live && data.op==='cancel' && data.run===run)
      writeFileSync(root+'/'+run+'.cancel','stop',{mode:0o600})
    const state=JSON.parse(readFileSync(root+'/'+run+'.view','utf8'))
    if (state.run!==run) throw Error('Wrong round')
    if (state.status==='running' && Date.now()-state.at>10000) state.status='unknown'
    return state
  })
  if (scenario==='report') return
  service=probe(orca.host,root,project,allowed,live)
  orca.hooks.on('agent.launch.before',service.hook)
  server=createServer(wire=>accept(wire,scenario==='lost'))
  await new Promise((resolve,reject)=>{
    server.once('error',reject)
    server.listen(root+'/probe.sock',resolve)
  })
  orca.panels.handle('probe',data=>{
    if (data?.run!==run) throw Error('Wrong round')
    if (data.op==='ready') return {run}
    return service.request({attempt:data.attempt,op:data.op})
  })
}

export async function deactivate() {
  server?.close()
  await service?.shutdown()
}
