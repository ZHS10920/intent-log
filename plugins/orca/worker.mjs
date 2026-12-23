import {daily} from './daily.mjs'
import { controller, lastRun, launch } from './coordination.mjs'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'

const root = fileURLToPath(new URL('../../', import.meta.url))
const sample = ['Orders', 'Client', 'Format'].map(name => join(root, 'artifacts/orca-011', name))

// The component lives in the trusted development checkout, never in the selected worktree.
export function runPython(message, signal, executable = '/usr/bin/python3') {
  signal.throwIfAborted()
  return new Promise((resolve, reject) => {
    const child = spawn(executable, ['-I', '-B', '-c',
      "import sys;sys.path.insert(0,sys.argv[1]);from runpy import run_module;run_module('examples.orca_compare',run_name='__main__')",
      root], {cwd: root, env: {PATH: '/usr/bin:/bin', LANG: 'en_US.UTF-8'}, stdio: ['pipe','pipe','ignore']})
    const stop = () => {
      if (!child.killed) child.kill('SIGTERM')
    }
    signal.addEventListener('abort', stop, {once:true})
    let output = ''
    child.stdout.setEncoding('utf8')
    child.stdout.on('data', part => {
      output += part
      if (output.length > 32768) stop()
    })
    child.on('error', reject)
    child.stdin.on('error', stop)
    child.once('close', code => {
      signal.removeEventListener('abort', stop)
      if (code !== 0 || signal.aborted || output.length > 32768) return reject(Error('execution'))
      try { resolve(JSON.parse(output)) } catch (error) { reject(error) }
    })
    child.stdin.end(JSON.stringify(message))
  })
}

function bind(list, paths) {
  const rows = paths.map(path => {
    const matches = list.workspaces.filter(w => w.path === path && w.hostId === 'local' && w.kind === 'worktree')
    return matches.length === 1 ? matches[0] : null
  })
  if (rows.some(w => !w?.projectId || !w.id || w.projectId !== rows[0].projectId)
      || new Set(rows.map(w => w.id)).size !== 3) return null
  return [rows[0].projectId, ...rows.map(w => w.id)]
}

export function bridge(host, paths = sample, run = runPython) {
  let busy = false
  return async (data, signal = new AbortController().signal) => {
    // Each window previews independently. Only a comparison runs candidate code.
    const comparing = data?.op === 'compare'
    if (comparing && busy) return {error:'上次检查尚未结束，请稍后重试'}
    if (comparing) busy = true
    const timeout = AbortSignal.timeout(60000)
    const current = AbortSignal.any([signal, timeout])
    try {
      const binding = bind(await host.call('workspace.list', {}, {signal:current}), paths)
      if (!binding) return {error:'请添加本地 Orders 示例，检查 Client 和 Format 工作区是否可见'}
      current.throwIfAborted()
      if (data.op === 'preview') {
        const result = await run({op:'preview'}, current)
        current.throwIfAborted()
        return {...result, binding}
      }
      if (data.op !== 'compare' || JSON.stringify(data.preview?.binding) !== JSON.stringify(binding)) {
        return {error:'工作区已改变，请重新预览'}
      }
      const {versions, suite} = data.preview
      const result = await run({op:'compare', preview:{versions, suite}, commits:data.commits}, current)
      current.throwIfAborted()
      return result
    } catch {
      return {error:timeout.aborted ? '检查超过 60 秒' : signal.aborted ? '已取消' : '请检查 Orca 连接与本机 Python 环境'}
    } finally {
      if (comparing) busy = false
    }
  }
}

let runs,collaboration

export function deactivate() {
  return Promise.all([runs?.close(),collaboration?.close()])
}

export default function activate(orca) {
  collaboration=daily(orca.host,state=>orca.panels.post('dailyProgress',state))
  orca.panels.handle('daily',(data,{signal}={})=>collaboration.request(data,signal))
  const paths = ['Orders','Client','Format'].map(name => join(root,'artifacts/orca-012',name))
  runs = controller(async () => bind(await orca.host.call('workspace.list', {},
    {signal:AbortSignal.timeout(8000)}),paths),
    (message,update) => launch(root,message,update), state => {
      orca.panels.post('progress',state)
      const text = 'Orders · '+state.run.slice(-6)+' · '+state.status
      void orca.host.call('statusBar.update',{id:'orders',text}).catch(()=>{})
    }, lastRun(root))
  orca.panels.handle('coordination', data => runs.request(data))
  const request = bridge(orca.host)
  orca.panels.handle('orders', (data, {signal}) => request(data, signal))
}
