import { defineCheck } from 'orca/testing'

// The offline renderer has no local Git workspaces. Exercise both initial views.
export default defineCheck({
  preview: {requests:{orders:{
    versions:{A:['2'.repeat(40),'1'.repeat(40)], B:['4'.repeat(40),'3'.repeat(40)],
              C:['6'.repeat(40),'5'.repeat(40)]},
    suite:'fixture', binding:[]
  }}},
  missing: {requests:{orders:{error:'请添加本地 Orders 示例'}}}
})
