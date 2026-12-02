// The applicant sends per-invitation digests. The inviter returns only one aggregate per domain.
import { createHash, randomUUID } from 'node:crypto'

const pageSize = 1024
export class MergePreview {
  constructor(sender) {
    this.sender = sender
    this.plan = randomUUID()
    this.domains = new Map()
  }
  async compare(domain, offset, rows, done, load) {
    let state = this.domains.get(domain)
    if (!state) {
      if (offset !== 0) throw new Error('预览位置无效。')
      state = {ready:load().then(entries => new Map(entries)), offset:0, last:'', same:0, different:0, accepted:new Map()}
      this.domains.set(domain,state)
    }
    if (state.counts) return {counts:state.counts, plan:this.plan}
    const known = await state.ready
    const digest=createHash('sha256').update(JSON.stringify(rows)).digest('hex')
    if (offset < state.offset && state.accepted.get(offset)===digest) return {}
    if (offset !== state.offset || (!done && rows.length !== pageSize) ||
        rows.some(([key],i) => key <= (i ? rows[i-1][0] : state.last))) throw new Error('预览已改变，请重新生成邀请。')
    for (const [key,value] of rows) {
      if (known.has(key)) {
        if (known.get(key)===value) state.same++
        else state.different++
      }
      state.last=key
    }
    state.accepted.set(offset,digest)
    state.offset+=rows.length
    if (!done) return {}
    const overlap=state.same+state.different
    state.counts={localOnly:state.offset-overlap,remoteOnly:known.size-overlap,same:state.same,different:state.different}
    state.ready=null
    state.accepted.clear()
    return {counts:state.counts,plan:this.plan}
  }
  counts(domains) {
    const counts={}
    for (const domain of domains) {
      const result=this.domains.get(domain)?.counts
      if (!result) throw new Error('请先预览所选数据。')
      counts[domain]=result
    }
    return counts
  }
}

export async function compareInvite(endpoint,invite,domains,manifest) {
  const counts={}
  let plan
  for (const domain of domains) {
    const entries=await manifest(domain)
    for (let offset=0; offset===0 || offset<entries.length; offset+=pageSize) {
      const rows=entries.slice(offset,offset+pageSize)
      const done=offset+rows.length>=entries.length
      const {body}=await endpoint.request(invite.address,{op:'compare',dataset:invite.dataset,token:invite.token,domain,offset,rows,done})
      if (body.counts) { counts[domain]=body.counts; plan=body.plan; break }
      if (done) throw new Error('未取得预览结果。')
    }
  }
  return {counts,plan}
}
