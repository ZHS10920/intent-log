import {defineCheck} from 'orca/testing'

export default defineCheck({
  idle:{requests:{coordination:{run:'',status:'idle',seq:0}}},
  repaired:{requests:{coordination:{run:'1797436800000-12345678abcdef01',status:'complete',
    mode:'late',budget:1,seq:40,evaluation:39,repairs:1,failed:[],failures:['client.paid','client.open'],
    roles:{A:'已发布',B:'已发布',C:'已发布'},commits:{A:'e803af9',B:'913db88',C:'076ef46'}}}}
})
