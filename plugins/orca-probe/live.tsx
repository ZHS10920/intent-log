import {atom,read,set,plugin,Button,Stack,Heading,Text,Card} from 'orca'

type Summary={run:string;status:string;lines:string[]}
declare module 'orca' {
  interface PluginRequests {ordersLab:{input:{op:string;run?:string};output:Summary}}
}
const state=atom<Summary|null>(null)
async function refresh(op='status') {
  try {set(state,await plugin.request('ordersLab',{op,run:read(state)?.run || ''}))}
  catch {set(state,null)}
}
export function setup() {void refresh()}
export default function Panel() {
  const s=read(state)
  const labels:Record<string,string>={idle:'等待实验',running:'运行中',unknown:'待核查',
    interrupted:'已中断',complete:'联合验收通过',incomplete:'未通过'}
  return <Stack gap="md">
    <Heading>订单实验 · Claude Code</Heading>
    <Text>{s ? labels[s.status] : '连接待核查'}</Text>
    {s && <Card><Stack gap="sm">
      <Text muted>{s.run}</Text>
      {s.lines.map(line=><Text size="sm">{line}</Text>)}
    </Stack></Card>}
    <Button onPress={()=>refresh()}>刷新证据</Button>
    {s?.status==='running' && <Button variant="outline" onPress={()=>refresh('cancel')}>停止本轮</Button>}
    <Text muted>关闭面板后继续运行。只能查看或停止已授权的本轮任务。</Text>
  </Stack>
}
