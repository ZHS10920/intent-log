// Real local reader and coordinator preview. No GUI, start, agent or network.
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {daily} from '../../plugins/orca/daily.mjs'

const {host,formal}=JSON.parse(readFileSync(0,'utf8'))
const service=daily({call:async method=>{
  assert.equal(method,'workspace.list')
  return host
}},()=>assert.fail('unexpected coordination'))
const query={project:'demo',ids:host.workspaces.map(w=>w.id).reverse(),op:'discover'}
const request=async data=>{
  const start=performance.now()
  const response=await service.request(data)
  return [response,Math.round(performance.now()-start)]
}
try {
  const [catalog,catalogMs]=await request({op:'catalog'})
  assert.equal(catalog.profiles.length,formal?1:0)
  const [scan,coldMs]=await request(query)
  assert.ok(scan.digest,scan.reason)
  const [repeat,refreshMs]=await request(query)
  assert.equal(repeat.digest,scan.digest)
  assert.equal(repeat.parsed,0)
  const report={catalogMs,coldMs,refreshMs,files:scan.files,bytes:scan.bytes,parsed:scan.parsed,
    failed:scan.counts.failed,repeatParsed:repeat.parsed}
  if(formal){
    assert.deepEqual(scan.pick,{A:'A',B:'B'})
    const [review,previewMs]=await request({op:'preview',pick:scan.pick,project:'demo'})
    assert.ok(review.digest && review.digest!==scan.digest,review.reason)
    report.previewMs=previewMs
  } else assert.ok(!scan.pick)
  console.log(JSON.stringify(report))
} finally {
  await service.close()
}
