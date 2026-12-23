import {atom, read, set, plugin, Badge, Button, Card, CodeView, Heading, Row, Select, Stack,
        Text, type PanelContext} from 'orca'

type Work = {id:string; projectId:string; project:string; branch:string}
type Pick = Record<string,string>
type Rule = {provider?:string;caller?:string;definition:string;defined:number;symbol:string;
  path:string;scope:string;line:number;matrix:string;cause:string;checks:string[];
  shape?:{pos:number;keys:string[]};old?:[string,string,boolean][];new?:[string,string,boolean][]}
type View = {
  rules?:Rule[];tests?:{path:string;line:number;name:string;kind:string;symbol:string;imported?:number}[]
  gaps?:{path:string;line:number;reason:string;count?:number}[];behavior?:string[]
  counts?:Record<string,number>;files?:number;bytes?:number;parsed?:number;parser?:string
  pick?:Pick;shared?:boolean;truncated?:boolean;templates?:string[]
  run?:string; status?:string; seq?:number; reason?:string; roles?:Pick; commits?:Pick
  evaluation?:number; repairs?:number; repairKind?:string; failures?:string[]; basisPassed?:boolean; failed?:string[]
  verified?:boolean; testCount?:number; edgeCount?:number;modules?:string[];profiles?:{project:string;base:string;suite?:string}[]; workspaces?:Work[]
  digest?:string; heads?:Pick; paths?:Record<string,string[]>; base?:string; suite?:string; tool?:string
}
type Command={op:string; ids?:string[]; project?:string; pick?:Pick; digest?:string; run?:string}
declare module 'orca' {
  interface PluginRequests {daily:{input:Command;output:View}}
  interface PluginPanelEvents {dailyProgress:View}
}

const state=atom<View>({})
const catalog=atom<View>({})
const preview=atom<View>({})
const selected=atom('')
const choices=atom<Pick>({})
const busy=atom(false)
const warning=atom('')
const ids=atom<string[]>([])
const result=atom<View>({})
const previousScan=atom('')
const tracking=atom(false)
const checking=atom(false)
const details=atom(false)
let pending:AbortController|undefined
const causes:Pick={provider:'接口变更已影响基线调用',caller:'调用方在旧版也失败',combination:'仅组合后不兼容',
  needs_new:'需要新版共同交付',baseline:'基线已有问题',compatible:'参数匹配',unaligned:'历史归因未知'}
const summaries:Pick={empty:'等待首次提交',no_rules:'未发现可检查的调用',partial:'检查范围不完整',
  matched:'已检查的参数匹配',findings:'发现调用不兼容',refused:'无法完成检查'}
const labels:Pick={idle:'未开始',starting:'验证基线',running:'协作中',stopping:'正在停止',
  interrupted:'已中断',incomplete:'未通过',complete:'联合验收通过',unknown:'待核查',refused:'未启动'}
const titles:Pick={A:'库接口',B:'调用方',C:'独立任务'}
const reasons:Pick={overlap:'多个分支修改了同一路径，无法组合',ambiguous_base:'共同基线不唯一',
  shallow:'浅历史无法证明共同基线',stale:'读取时提交已变化，请重新检查',reader_lost:'分析进程中断，结果不可用',
  timeout:'超过 15 秒，结果不可用',file_limit:'超过 2,000 个 Python 文件',byte_limit:'总输入超过 16 MiB',
  blob_limit:'单文件超过 256 KiB',git_unavailable:'无法读取 Git 对象或共同基线',binding:'请检查本地项目与工作区绑定',dirty_workspace:'有未提交的文件，请先处理',
  outside_scope:'提交包含授权范围外的变更',untrusted_profile:'项目配置或检查版本不匹配',
  preview_expired:'工作区或配置已变化，请重新预览',previous_unknown:'上轮清理未确认，请核查本机记录',
  baseline_failed:'基线未通过检查',failed_on_original_basis:'首投在旧接口下也失败，未派修',
  mixed_failure:'混合失败 · B 在新旧接口下的失败项不同，未自动派修。',
  ambiguous_failure:'无法确认失败原因，未自动派修。',unstable_defect:'复测结果不一致，未自动派修。',
  cancelled:'本轮已取消',host_lost:'宿主连接已断开',SandboxUnavailable:'系统隔离不可用'}

function update(s:View){
  const previous=read(state)
  if(s.run && s.run===previous.run && (s.seq||0)<(previous.seq||0)) return
  set(state,s)
  if(s.run) {stopScan(true);set(catalog,{}); set(preview,{})}
}
function stopScan(clear:boolean){
  pending?.abort()
  pending=undefined
  set(checking,false)
  set(tracking,false)
  if(clear){
    const digest=read(result).digest
    if(digest) void plugin.request('daily',{op:'release',digest}).catch(()=>{})
    set(previousScan,'')
    set(result,{})
    set(details,false)
  }
}
function choose(value:string) {
  stopScan(true)
  set(ids,[])
  set(selected,value)
  set(choices,{})
  set(preview,{})
}
function toggle(id:string){
  const list=read(ids)
  if(list.length===3 && !list.includes(id)) return
  stopScan(true)
  set(preview,{})
  set(ids,list.includes(id)?list.filter(x=>x!==id):[...list,id])
}
function remember(){
  const last=read(result)
  if(last.digest) set(previousScan,'上次 · '+last.digest.slice(0,8)+' · '+(last.counts?.failed||0)+' 处不兼容（已过期）')
  set(result,{})
}
async function scan(watch:boolean){
  stopScan(false)
  set(preview,{})
  set(warning,'')
  set(tracking,watch)
  const controller=pending=new AbortController()
  const project=read(selected), selection=read(ids)
  let probe=watch
  try {
    do {
      if(!probe) {remember();set(checking,true)}
      const reply=await plugin.request('daily',{op:probe?'observe':'discover',project,ids:selection},
        {signal:controller.signal,timeoutMs:30000})
      if(controller!==pending) return
      set(checking,false)
      if(reply.status==='changed' || (watch && reply.reason==='stale')){
        probe=false
        continue
      }
      if(reply.status==='refused' || !reply.digest){
        remember()
        set(warning,reasons[reply.reason||'']||reply.reason||'工作区已变化')
        return
      }
      if(reply.digest!==read(result).digest) set(result,reply)
      probe=true
    } while(watch)
  } catch {
    if(controller===pending){remember();set(warning,'连接中断，请重新检查')}
  } finally {
    if(controller===pending) stopScan(false)
  }
}
async function send(command:Command){
  if(read(busy)) return
  if(command.op!=='status') stopScan(true)
  set(busy,true)
  set(warning,'')
  try {
    const result=await plugin.request('daily',command)
    if(result.status==='refused'){
      set(preview,{})
      set(warning,reasons[result.reason||''] || result.reason || '请求未通过')
    } else if(command.op==='catalog' && result.workspaces){
      set(catalog,result)
      choose(result.workspaces[0]?.projectId || '')
    } else if((command.op==='preview'||command.op==='verifyTests') && result.digest) set(preview,result)
    else update(result)
  } catch { set(warning,'连接中断，请刷新核对状态') }
  finally {set(busy,false)}
}
export function setup(ctx:PanelContext) {
  ctx.subscriptions.push(plugin.on('dailyProgress',update))
  ctx.subscriptions.push({dispose(){stopScan(true)}})
  void send({op:'status'}).then(()=>{
    if(!['starting','running','stopping'].includes(read(state).status||'')) void send({op:'catalog'})
  })
}

export default function Panel(){
  const s=read(state), c=read(catalog), p=read(preview)
  const d=read(result), chosen=read(ids), watch=read(tracking)
  const branch=(id?:string)=>id?rows.find(w=>w.id===id)?.branch||'未知分支':'基线'
  const location=(r:Rule)=>branch(r.provider)+' → '+(r.caller?branch(r.caller):'其他调用方')+
    ' · '+r.symbol+' · '+r.definition+':'+r.defined+' → '+r.path+':'+r.line+' '+r.scope
  const params=(args?:[string,string,boolean][])=>args?args.map(a=>(a[1]==='kw'?'仅关键字 ':'')+a[0]+(a[2]?'':'?')).join(', '):'未知'
  const active=['starting','running','stopping'].includes(s.status||'')
  const project=read(selected), pick=read(choices)
  const rows=(c.workspaces||[]).filter(w=>w.projectId===project)
  const profile=c.profiles?.find(x=>x.project===project)
  const projects=(c.workspaces||[]).filter((w,i,list)=>list.findIndex(x=>x.projectId===w.projectId)===i)
  return <Stack gap="md">
    <Row justify="between">
      <Heading>项目协作</Heading>
      {!d.digest && <Badge tone={s.status==='complete'?'success':active?'accent':'neutral'}>{labels[s.status||'']||'连接中'}</Badge>}
    </Row>
    {s.run && !d.digest && <Card title="正式协作记录"><Stack gap="sm">
      <Text muted size="xs">{s.run} · #{s.seq||0} · 修复 {s.repairs||0}/1</Text>
      {Object.keys(s.roles||{}).map(r=><Row justify="between">
        <Text>{r} · {titles[r]}</Text>
        <Text size="sm">{s.commits?.[r]?.slice(0,8)} {s.roles?.[r]}</Text>
      </Row>)}
      {s.failures && <Text tone="warning">曾失败 · {s.failures.join('、')}</Text>}
      {s.repairKind==='own_defect' && <Text size="sm">自身缺陷 · B 在新旧接口下均失败，已安排原会话修复一次。</Text>}
      {s.repairKind==='combination_only' && <Text size="sm">依赖冲突 · B 在旧接口下通过，仅组合后失败，已安排原会话修复一次。</Text>}
      {!s.repairKind && s.basisPassed && !!s.repairs && <Text size="sm">原提交在旧接口下通过，已给 B 一次修订机会。</Text>}
      {s.evaluation && <Text size="sm">固定组合 #{s.evaluation} · {s.failed?.length||0} 项失败</Text>}
      {s.status==='complete' && <Text muted>仅对上述提交有效，未合并分支。</Text>}
      {s.reason && <Text tone="warning">{reasons[s.reason]||s.reason}</Text>}
    </Stack></Card>}
    {!active && !c.workspaces && <Button onPress={()=>send({op:'catalog'})}>选择已有工作区</Button>}
    {!active && c.workspaces && <Stack gap="sm">
      {!projects.length && <Text>未找到本机 Git 工作区</Text>}
      {projects.length>0 && <Select label="项目" value={project} onChange={choose}
         options={projects.map(w=>({value:w.projectId,label:w.project}))}/>}
      {project && <Card title="检查依赖 · 只读"><Stack gap="sm">
        <Text muted>选 2～3 个分支。只读共同基线和已提交的 Python 文件，不含未提交编辑，不运行项目代码。</Text>
        {rows.map(w=><Button variant="outline" onPress={()=>toggle(w.id)}>{(chosen.includes(w.id)?'已选 · ':'选择 · ')+w.branch}</Button>)}
        {chosen.length>=2 && !read(checking) && !watch &&
          <Button onPress={()=>scan(false)}>检查依赖</Button>}
        {read(checking) && <Text>正在检查最新提交…</Text>}
        {(watch || read(checking)) && <Button onPress={()=>stopScan(false)}>{watch?'停止跟踪':'取消检查'}</Button>}
        {read(previousScan) && <Text muted>{read(previousScan)}</Text>}
        {d.digest && <Stack gap="sm">
          {watch && <Text muted>跟踪中 · 每 10 秒核对一次提交</Text>}
          <Heading level={3}>{summaries[d.status||'']} · {d.counts?.failed||0} 处不兼容</Heading>
          <Text muted>基线 {d.base?.slice(0,8)} · {chosen.map(id=>branch(id)+' '+d.heads?.[id]?.slice(0,8)).join(' · ')}</Text>
          {d.shared && <Text>共同提交不计入独立差异。</Text>}
          <Text>已检查 {d.counts?.rules||0} 处调用 · {d.counts?.gaps||0} 组缺口 · {d.counts?.tests||0} 个测试候选</Text>
          {!read(details) && d.rules?.filter(r=>r.matrix.endsWith('0')||r.cause==='needs_new').map(r=>
            <Text>{location(r)+' · '+causes[r.cause]+' · '+r.checks[3]}</Text>)}
          {d.truncated && <Text tone="warning">明细已截断，仅显示部分结果。</Text>}
          <Text muted>行为未验证，未执行测试，未派修。</Text>
          {!watch && <Button variant="outline" onPress={()=>{void scan(true)}}>跟踪新提交</Button>}
          <Button variant="ghost" onPress={()=>set(details,!read(details))}>{read(details)?'收起明细':'查看检查明细'}</Button>
          {read(details) && <Stack gap="sm">
            <Text muted>Python {d.parser} · {d.files} 文件 · {d.bytes} 字节 · {d.templates?.join(' / ')}</Text>
            <Text>四格顺序为旧接口旧调用、旧接口新调用、新接口旧调用、新接口新调用。1 匹配，0 失败，? 未知。</Text>
            {d.rules?.map(r=><Text size="sm">{location(r)+' · '+r.matrix+' · '+causes[r.cause]+
              ' · 位置参数 '+r.shape?.pos+' · 关键字 '+r.shape?.keys.join(', ')+
              ' · 旧 ('+params(r.old)+') → 新 ('+params(r.new)+') · '+r.checks.join(' / ')}</Text>)}
            {d.behavior?.map(name=><Text>签名结构未变，行为未验证 · {name}</Text>)}
            {d.tests?.map(t=><Text>{t.kind==='direct'?'直接调用':t.kind==='caller'?'经调用方':'仅导入'} · {t.path}:{t.line} {t.name} · {t.symbol} · 导入行 {t.imported||t.line}</Text>)}
            {d.gaps?.map(g=><Text muted>{g.path}:{g.line} · {g.reason} × {g.count||1}</Text>)}
          </Stack>}
          {profile && d.pick && <Button onPress={()=>{
            set(choices,d.pick!)
            return send({op:'preview',project,pick:d.pick})
          }}>预览正式协作</Button>}
        </Stack>}
        {!profile && <Text muted>项目 {project} · 正式协作尚缺受信行为检查、修复范围和 Agent 绑定。</Text>}
      </Stack></Card>}
      {profile && <Stack gap="sm">
        <Text muted>已登记基线 · {profile.base.slice(0,12)}</Text>
        {['A','B','C'].map(r=><Select label={r+' · '+titles[r]} value={pick[r]||'__none__'}
          options={[{value:'__none__',label:r==='C'?'不参加':'选择分支'},...rows.map(w=>({value:w.id,label:w.branch}))]}
          onChange={v=>{
            const next={...read(choices)}
            if(v!=='__none__') next[r]=v
            else delete next[r]
            set(choices,next)
            set(preview,{})
          }}/>)}
        {pick.A && pick.B && (profile.suite!=='existing-unittest-v1'||pick.C) && !p.digest &&
          <Button onPress={()=>send({op:'preview',project,pick})}>{profile.suite==='existing-unittest-v1'?'预览已有测试':'预览协作范围'}</Button>}
      </Stack>}
      {p.digest && <Card><Stack gap="sm">
        <Heading level={3}>B 依赖 A · {p.suite}</Heading>
        {Object.keys(p.heads||{}).map(r=><Text size="sm">{r} · {p.heads?.[r]?.slice(0,8)} · {p.paths?.[r]?.join('、')}</Text>)}
        {p.suite==='existing-unittest-v1' && <Stack gap="sm">
          <Text>固定基线 {p.base?.slice(0,10)} · {p.testCount} 个 unittest 方法 · 不含 doctest</Text>
          <Text muted>{p.modules?.join('、')}</Text>
          <Text>本机隔离导入和执行，单次 30 秒，测试总计 300 秒。只读 Git，禁止网络和额外进程。</Text>
          {!p.verified && <Button onPress={()=>send({op:'verifyTests',project,pick,digest:p.digest})}>允许本轮隔离测试</Button>}
          {p.verified && <Text>实测 {p.edgeCount} 项经过 spy → take。A 改名优先。经复核的自身缺陷和依赖冲突共用一次修复机会，仅原 B 可修订 spy。C 只追加 nth 测试。</Text>}
        </Stack>}
        {p.suite!=='existing-unittest-v1' && <Text>仅 caller.C1 旧过新败时派修一次。隔离检查限 120 秒，本轮限 2 小时。仅读提交，不自动合并。</Text>}
        {(p.suite!=='existing-unittest-v1'||p.verified) && <Button onPress={()=>send({op:'start',project,pick,digest:p.digest})}>确认并开始</Button>}
      </Stack></Card>}
    </Stack>}
    {(active || p.digest) && <Card title="给参与任务的 Agent"><Stack gap="sm">
      {p.tool && <Text muted size="xs">工具 · {p.tool}</Text>}
      <CodeView wrap code={'开工和交付前调用 intent-log sync。只改允许的路径。提交后用实际采用的依据执行 intent-log deliver --basis <id> --commit <完整 SHA>。收到 repair 时按新接口修订并重新提交。等待中断可用 intent-log wait --ticket <id>，不要循环唤起模型。'}/>
    </Stack></Card>}
    {read(warning) && <Text tone="warning">{read(warning)}</Text>}
    <Row gap="sm">
      {active && s.run && s.status!=='stopping' &&
        <Button variant="outline" onPress={()=>send({op:'cancel',run:s.run})}>停止协作</Button>}
      <Button variant="ghost" onPress={()=>send({op:c.workspaces?'catalog':'status'})}>刷新</Button>
    </Row>
    <Text muted size="sm">复用现有会话。关闭面板停止跟踪，正式协作继续运行，停止协作不会关闭 Agent。</Text>
  </Stack>
}
