import { assert, mockHost, mount, test } from 'orca/testing'
import * as panel from '../panel'

test('AC-02/03/06/07 switching commits clears the old verdict and exposes evidence', async () => {
  const versions = {A:['a2','a1'],B:['b2','b1'],C:['c2','c1']}
  const requests = {orders: (data) => {
    if (data.op === 'preview') return {versions, binding:[], suite:'sample'}
    const failed = ['client.paid']
    const oldClient = data.commits.B === 'b1'
    const [old, next] = oldClient ? [[], failed] : [failed, []]
    return {commits:data.commits, hashes:{}, suite:'sample', owners:{'client.paid':'B'},
      old, new:next, added:next, removed:old, persistent:[]}
  }}
  const view = await mount(panel,{host:mockHost({requests})})
  await view.press({text:'比较版本'})
  assert.ok(view.find({text:'新增'}))
  await view.select({label:'B · 客户端与示例'}, 'b2')
  assert.ok(!view.find({text:'新增'}))
  await view.press({text:'比较版本'})
  assert.ok(view.find({text:'全部通过'}))
  await view.press({text:'检查明细 · 新增 0 / 消失 1 / 持续 0'})
  assert.ok(view.find({text:'检查套件 · sample'}))
  assert.deepEqual(view.errors,[])
  assert.deepEqual(view.refusals,[])
  await view.unmount()
})
