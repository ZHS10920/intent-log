import {atom, read, set, plugin, Badge, Button, Card, Heading, Row, Select, Stack,
        Text, type PanelContext} from 'orca'

type State = {
  run:string; status:string; seq:number; revision?:number; mode?:string; budget?:number
  roles?:Record<string,string>; commits?:Record<string,string>; repairs?:number
  failures?:string[]; failed?:string[]; evaluation?:number; reason?:string
}
type Command = {op:'status'} | {op:'cancel';run:string} |
  {op:'start';previous:string;mode:string;budget:number}

declare module 'orca' {
  interface PluginRequests { coordination:{input:Command;output:State} }
  interface PluginPanelEvents { progress:State }
}

const modes = [
  {value:'late',label:'B 先交付 · A 随后换版'},
  {value:'early',label:'A 先换版 · B 按旧版交付'},
  {value:'compatible',label:'B 已适配新版'},
  {value:'invalid',label:'A 迁移无效'}
]
const labels:Record<string,string> = {idle:'待开始',starting:'核对工作区',running:'进行中',
  stopping:'正在停止',complete:'联合验收通过',incomplete:'未通过',interrupted:'已中断',
  unknown:'结果未知',unbound:'工作区未就绪'}
const reasons:Record<string,string> = {
  invalid_migration:'A 的迁移未通过检查', repair_exhausted:'B 的修复额度已用完',
  cancelled:'本轮已取消', timeout:'运行超时', SandboxUnavailable:'隔离环境不可用',
  superseded_integration:'验收期间版本已改变', failed_checks:'交付检查未通过',
  DeliveryError:'请检查示例工作区、分支和交付标记'
}
const previous = atom<State|null>(null)
const mode = atom('late')
const budget = atom('1')
const error = atom(false)

function update(state:State) {
  if ((read(previous)?.revision || 0) > (state.revision || 0)) return
  set(previous,state)
  set(error,false)
}
async function send(data:Command) {
  try { update(await plugin.request('coordination',data)) }
  catch { set(error,true) }
}

export function setup(ctx:PanelContext) {
  ctx.subscriptions.push(plugin.on('progress',update))
  void send({op:'status'})
}

export default function Panel() {
  const s = read(previous)
  const active = s && ['starting','running','stopping'].includes(s.status)
  return <Stack gap="md">
    <Row justify="between">
      <Heading>订单协作</Heading>
      <Badge tone="neutral">本地脚本</Badge>
    </Row>
    {s && !read(error) && <Card><Stack gap="sm">
      <Row justify="between">
        <Badge tone={s.status==='complete'?'success':active?'accent':s.status==='idle'?'neutral':'warning'}>
          {labels[s.status]}</Badge>
        {s.run && <Text muted size="xs">#{s.seq} · 修复 {s.repairs || 0} 次</Text>}
      </Row>
      {s.status==='idle' && <Text muted>从同一份初始契约分配三个独立工作区。</Text>}
      {s.mode && <Text size="sm">{modes.find(x=>x.value===s.mode)?.label} · 额度 {s.budget}</Text>}
      {['A','B','C'].map((owner,i) => <Row justify="between">
        <Text>{owner} · {['订单契约','客户端与示例','金额格式化'][i]}</Text>
        <Text muted size="sm">{s.commits?.[owner]?.slice(0,7)} {s.roles?.[owner] || '待分配'}</Text>
      </Row>)}
      {s.failures && <Text size="sm">初次不兼容 · {s.failures.join('、')}</Text>}
      {s.evaluation && <Text size="sm">联合检查 #{s.evaluation} · {s.failed?.length} 项失败</Text>}
      {s.reason && <Text tone="warning">{reasons[s.reason] || s.reason}</Text>}
      {s.status==='unbound' && <Text>请添加 012 的 Orders 仓库并显示外部工作区。</Text>}
      {s.status==='unknown' && <Text>请核对本地事件归档。本轮不会自动重试。</Text>}
      {s.run && <Text muted size="xs">{s.run}</Text>}
    </Stack></Card>}
    {s && !active && <Stack gap="sm">
      <Select label="交付时序" value={read(mode)} options={modes} onChange={v=>set(mode,v)}/>
      <Select label="B 的修复额度" value={read(budget)}
        options={[{value:'1',label:'最多一次'},{value:'0',label:'仅检查'}]} onChange={v=>set(budget,v)}/>
    </Stack>}
    <Row gap="sm">
      {s && !active && !read(error) && <Button onPress={()=>send({op:'start',previous:s.run,
        mode:read(mode),budget:Number(read(budget))})}>开始协作</Button>}
      {s && active && s.status!=='stopping' &&
        <Button variant="outline" onPress={()=>send({op:'cancel',run:s.run})}>取消本轮</Button>}
      <Button variant="ghost" onPress={()=>send({op:'status'})}>刷新状态</Button>
    </Row>
    {read(error) && <Text tone="warning">连接中断，请刷新确认本轮状态。</Text>}
    <Text muted size="sm">仅写入示例分支和本地归档。关闭面板后继续运行。</Text>
  </Stack>
}
