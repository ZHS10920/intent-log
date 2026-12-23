import {defineCheck} from 'orca/testing'
export default defineCheck({
  idle:{requests:{daily:{status:'idle'}}},
  repairing:{requests:{daily:{run:'0123456789abcdef',status:'running',seq:27,repairs:1,
    roles:{A:'已发布',B:'修复待领取',C:'已通过'},commits:{A:'1354ab67',B:'bb817992',C:'d10cdaf2'},
    failures:['caller.C1'],basisPassed:true}}}
})
