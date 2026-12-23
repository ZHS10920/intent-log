import {
  atom, read, set, plugin, Badge, Button, Card, Heading, Row, Select,
  Separator, Stack, Text
} from 'orca'

type Picks = Record<'old' | 'new' | 'B' | 'C', string>
type Preview = {versions: Record<'A' | 'B' | 'C', string[]>; binding: string[]; suite: string}
type Report = {
  commits: Picks; hashes: Record<string,string>; suite: string
  owners: Record<string,string>; added: string[]; removed: string[]; persistent: string[]
  old: string[]; new: string[]
}
declare module 'orca' {
  interface PluginRequests {
    orders: {
      input: {op:'preview'} | {op:'compare'; preview:Preview; commits:Picks}
      output: Preview | Report | {error:string}
    }
  }
}

const preview = atom<Preview | null>(null)
const picks = atom<Picks | null>(null)
const report = atom<Report | null>(null)
const note = atom('')
const details = atom(false)
const busy = atom(false)
let active: AbortController | undefined

function cancel() {
  active?.abort()
  active = undefined
  set(busy, false)
  set(note, '已取消')
}

async function request(op: 'preview' | 'compare') {
  if (active) return
  const controller = new AbortController()
  active = controller
  set(busy, true)
  set(details, false)
  set(report, null)
  set(note, '')
  if (op === 'preview') {
    set(preview, null)
    set(picks, null)
  }
  try {
    const response = await plugin.request('orders', op === 'preview' ? {op} :
      {op, preview:read(preview)!, commits:read(picks)!}, {signal:controller.signal, timeoutMs:75000})
    if (active !== controller) return
    if ('error' in response) set(note, '无法判定 · ' + response.error)
    else if ('versions' in response) {
      const {A,B,C} = response.versions
      set(preview,response)
      set(picks,{old:A[1], new:A[0], B:B[1], C:C[0]})
    } else set(report,response)
  } catch {
    if (active === controller) set(note, '无法判定 · 请求中断，请重新预览')
  } finally {
    if (active === controller) {
      active = undefined
      set(busy,false)
    }
  }
}

export function setup() {
  void request('preview')
  return cancel
}

const fields = [
  ['old','A','A · 基线契约','v2','v1'],
  ['new','A','A · 目标契约','v2','v1'],
  ['B','B','B · 客户端与示例','v2','v1'],
  ['C','C','C · 金额格式化','修订版','初版']
] as const

function results(r:Report) {
  const changed = [...r.added,...r.removed,...r.persistent]
  return <Stack gap="sm">
    <Row justify="between">
      <Heading level={3}>目标组合</Heading>
      <Badge tone={r.new.length ? 'danger' : 'success'}>{r.new.length ? r.new.length + ' 项失败' : '全部通过'}</Badge>
    </Row>
    <Text muted size="sm">基线 {r.old.length} 项失败 · 共 {Object.keys(r.owners).length} 项检查</Text>
    {changed.map(id => <Row justify="between">
      <Text>{r.owners[id]} · {id}</Text>
      {r.added.includes(id) ? <Badge tone="danger">新增</Badge> :
        r.removed.includes(id) ? <Badge tone="success">消失</Badge> : <Badge tone="warning">持续</Badge>}
    </Row>)}
    <Text muted size="xs">{['B','C'].map(who => who + ' ' +
      (r.new.some(id => r.owners[id] === who) ? '未通过' : '通过')).join('   /   ')}</Text>
  </Stack>
}

export default function Panel() {
  const p = read(preview), selected = read(picks), r = read(report)
  return <Stack gap="md">
    <Row justify="between">
      <Heading>订单契约复检</Heading>
      <Badge tone="accent">本地示例</Badge>
    </Row>
    <Text muted size="sm">只比较已提交的四个文件。固定 B、C，替换 A。未提交的修改不参与检查。</Text>
    {p && selected && <Stack gap="sm">
      {fields.map(([key,owner,label,head,previous]) =>
        <Select label={label} value={selected[key]}
          options={p.versions[owner].map((value,i) => ({value,label:(i ? previous : head) + '   ·   ' + value.slice(0,10)}))}
          onChange={value => {
            if (active) cancel()
            set(details,false)
            set(report,null)
            set(note,'')
            set(picks,{...read(picks)!,[key]:value})
          }}/>)}
    </Stack>}
    <Row gap="sm">
      {read(busy) ? <Button variant="outline" onPress={cancel}>取消</Button> :
        selected && <Button onPress={() => request('compare')}>比较版本</Button>}
      {read(busy) ? <Text muted>{selected ? '正在隔离检查…' : '读取提交…'}</Text> :
        <Button variant="ghost" onPress={() => request('preview')}>重新预览</Button>}
    </Row>
    {read(note) && <Text tone="warning">{read(note)}</Text>}
    {r && <Card>{results(r)}</Card>}
    {selected && <Stack gap="xs">
      <Separator/>
      <Button variant="ghost" size="sm" onPress={() => set(details,!read(details))}>
        {read(details) ? '收起明细' : r ?
          `检查明细 · 新增 ${r.added.length} / 消失 ${r.removed.length} / 持续 ${r.persistent.length}` :
          '查看完整提交 ID'}
      </Button>
      {read(details) && <Stack gap="xs">
        {fields.map(([key,,label]) => <Text size="xs">{label} · {selected[key]}</Text>)}
        {r && Object.entries(r.owners).map(([id,owner]) =>
          <Text size="xs">{owner} · {id}　{r.old.includes(id) ? '失败' : '通过'} → {r.new.includes(id) ? '失败' : '通过'}</Text>)}
        {r && Object.entries(r.hashes).map(([name,hash]) => <Text size="xs">{name} · {hash}</Text>)}
        <Text muted size="xs">检查套件 · {p?.suite}</Text>
      </Stack>}
    </Stack>}
  </Stack>
}
