import test from 'node:test'
import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'node:net'
import { BusinessWorker } from '../../packages/dsh-alcor-organizer/src/business.js'
import { localNetwork, PeerReplica } from '../../packages/dsh-alcor-organizer/src/peer-replica.js'
import { python } from './platform-python.mjs'

const domains=['tasks','calendar','bills']
const workerScript=new URL('../../packages/dsh-alcor-secretary/business/worker.py',import.meta.url)
async function freePort() {
  const socket=createServer()
  await new Promise(resolve=>socket.listen(0,'127.0.0.1',resolve))
  const {port}=socket.address()
  await new Promise(resolve=>socket.close(resolve))
  return port
}
async function device(t, name) {
  const dir=await mkdtemp(join(tmpdir(),'alcor-peer-'+name))
  const business=new BusinessWorker(dir,{python,worker:workerScript})
  const seed=randomBytes(32)
  const node=new PeerReplica({file:join(dir,'devices.sqlite3'),credential:async()=>seed,
    worker:req=>business.call('peer_sync',req),interval:3600000})
  t.after(async()=>{await node.close();await business.close();await rm(dir,{recursive:true,force:true})})
  await node.control({op:'start',mode:'network',host:'127.0.0.1',port:await freePort()})
  return {node,business,call:(domain,method,args)=>business.call('invoke',{domain,method,arguments:args})}
}
async function pair(a,b,scope=domains,write=true) {
  const {invite}=await a.control({op:'invite',domains:scope,write})
  const {plan}=await b.control({op:'compare',invite,domains:scope,write})
  await b.control({op:'join',invite,plan,name:'Other device',domains:scope,write})
  assert.equal(a.state().requests[0].id,b.self)
  await a.control({op:'approve',id:b.self,domains:scope,write})
  await b.finishJoin()
  assert.equal(b.state().owner,a.self)
}
test('paired native replicas exchange all three domains over pinned TLS; scoped relay survives the owner going offline', {timeout:60000}, async t=>{
  const a=await device(t,'a'), b=await device(t,'b'), c=await device(t,'c')
  await a.call('bills','create_ledger',{name:'Synthetic lunch',amount_minor:2500,currency:'CNY',entry_type:'expense',occurred_at:'2026-06-01T12:05:00+08:00'})
  await a.call('tasks','create_todo',{payload:{title:'Synthetic task'}})
  await a.call('calendar','create_event',{title:'Synthetic event',start_at:'2026-06-03T10:00:00+08:00',end_at:'2026-06-03T11:00:00+08:00'})
  await pair(a.node,b.node,domains,false)
  await pair(a.node,c.node,['tasks','calendar'])
  await b.node.sync(a.node.self)
  // The restricted receiver must not obtain billing data, even through a full replica.
  await c.node.sync(a.node.self)
  const records=async d=>(await d.business.call('records')).map(r=>r.title)
  await a.call('tasks','create_todo',{payload:{title:'Synthetic late'}})
  // A manual sync on the author wakes the read-only peer; C never talks to the author again.
  await a.node.control({op:'sync',id:b.node.self})
  assert.ok(!(await records(c)).includes('Synthetic late'))
  await a.node.control({op:'pause'})
  await c.node.sync(b.node.self)
  assert.deepEqual((await records(b)).filter(x=>x.startsWith('Synthetic')).sort(),['Synthetic event','Synthetic late','Synthetic lunch','Synthetic task'])
  assert.deepEqual((await records(c)).filter(x=>x.startsWith('Synthetic')).sort(),['Synthetic event','Synthetic late','Synthetic task'])
  await assert.rejects(c.node.control({op:'invite',domains,write:true}))
  await assert.rejects(c.node.control({op:'conflicts',domain:'bills'}))
  assert.equal(b.node.state().local.write,false)
})

test('a revoked device is refused, and a known device can switch transports without a new invitation', {timeout:60000}, async t=>{
  const a=await device(t,'owner'), b=await device(t,'member')
  await assert.rejects(a.node.control({op:'start',mode:'iroh',host:'127.0.0.1',port:await freePort()}),/明确选择/)
  assert.equal(a.node.state().enabled,true)
  await pair(a.node,b.node)
  await b.node.sync(a.node.self)
  for (const d of [a,b]) {
    await d.node.control({op:'pause'})
    await d.node.control({op:'start',mode:'iroh',host:'127.0.0.1',port:await freePort(),relay:'https://127.0.0.1:1/'})
  }
  await assert.rejects(b.node.control({op:'address',id:a.node.self,address:b.node.state().address}))
  await b.node.control({op:'address',id:a.node.self,address:a.node.state().address})
  await b.call('tasks','create_todo',{payload:{title:'After switching paths'}})
  await b.node.control({op:'sync',id:a.node.self})
  assert.ok((await a.business.call('records')).some(r=>r.title==='After switching paths'))
  await a.node.control({op:'revoke',id:b.node.self})
  await assert.rejects(b.node.sync(a.node.self))
})

test('a cold member can replay witnessed revoked-author history through a peer with the owner offline', {timeout:60000}, async t => {
  const owner = await device(t, 'w-owner')
  const author = await device(t, 'w-author')
  const relay = await device(t, 'w-relay')
  const cold = await device(t, 'w-cold')
  for (const device of [owner, author, relay, cold]) device.node.tick = () => {} // control the offline order
  for (const device of [author, relay, cold]) await pair(owner.node, device.node, ['bills'])
  const config = { ...cold.node.config, op: 'start' }
  delete config.enabled
  await cold.node.control({ op:'pause' })
  const original = await author.call('bills', 'create_ledger', {
    name:'Witnessed expense', amount_minor:150, currency:'CNY', entry_type:'expense', occurred_at:'2026-06-01T12:00:00+08:00',
  })
  await owner.node.sync(author.node.self)
  await owner.call('bills', 'update_ledger', { id:original.id, patch:{note:'approved revision'} })
  await relay.node.sync(owner.node.self)
  await author.call('bills', 'create_ledger', {
    name:'Unwitnessed offline expense', amount_minor:42, currency:'CNY', entry_type:'expense', occurred_at:'2026-06-02T12:00:00+08:00',
  })
  await author.node.control({ op:'pause' })
  await owner.node.control({ op:'revoke', id:author.node.self })
  await relay.node.sync(owner.node.self)
  await owner.node.control({ op:'pause' })
  await cold.node.control(config)
  assert.equal((await cold.call('bills', 'list_ledger', {year:2026, month:6})).length, 0)
  const originalIncoming = relay.node.incoming.bind(relay.node)
  let corrupted = 0
  relay.node.incoming = async (...args) => {
    const result = await originalIncoming(...args)
    for (const row of result.events || []) {
      if (row.event.origin === author.node.self) { row.witness = '0'.repeat(128); corrupted++ }
    }
    return result
  }
  await assert.rejects(cold.node.sync(relay.node.self))
  assert.ok(corrupted)
  relay.node.incoming = originalIncoming
  await cold.node.sync(relay.node.self)
  const rows = await cold.call('bills', 'list_ledger', {year:2026, month:6})
  assert.deepEqual(rows.map(row => [row.id, row.name, row.note]), [[original.id, 'Witnessed expense', 'approved revision']])
  assert.equal(cold.node.peer(author.node.self), undefined)
})

test('an invitation cannot widen access, admit a second device, or survive expiry', async t => {
  const owner = await device(t,'issuer')
  const reader = await device(t,'reader')
  const stranger = await device(t,'stranger')
  await assert.rejects(reader.node.control({op:'preview',invite:'alcor1.not-an-invitation'}),/重新复制/)
  const scope = {domains:['tasks'],write:false}
  const {invite} = await owner.node.control({op:'invite',...scope})
  const {plan,counts}=await reader.node.control({op:'compare',invite,...scope})
  assert.ok(counts.tasks)
  const join = {op:'join',invite,plan,name:'Reader',...scope}
  await assert.rejects(reader.node.control({...join,domains:['tasks','bills']}))
  await reader.node.control(join)
  await assert.rejects(owner.node.control({op:'approve',id:reader.node.self,...scope,write:true}))
  await owner.node.control({op:'approve',id:reader.node.self,...scope})
  await reader.node.finishJoin()
  await assert.rejects(stranger.node.control(join))
  const expired = JSON.parse(Buffer.from(invite.slice(7),'base64url'))
  expired.expires = Date.now()-1
  await assert.rejects(stranger.node.control({op:'preview',invite:'alcor1.'+Buffer.from(JSON.stringify(expired)).toString('base64url')}))
  assert.equal(owner.node.state().peers.length,1)
})

test('first merge compares two nonempty ledgers without transferring bill contents before approval', async t => {
  const a=await device(t,'preview-owner'), b=await device(t,'preview-member')
  const scope={domains:['bills'],write:true}
  for (const [node,ids,amount] of [[a,['common','changed','only-a'],100],[b,['common','changed','only-b'],200]]) {
    for (const id of ids) {
      await node.call('bills','create_ledger',{id,name:id,amount_minor:id==='changed'?amount:50,currency:'CNY',
        entry_type:'expense',occurred_at:'2026-06-01T12:00:00+08:00'})
    }
  }
  const {invite}=await a.node.control({op:'invite',...scope})
  const {counts,plan}=await b.node.control({op:'compare',invite,...scope})
  assert.deepEqual(counts.bills,{localOnly:1,remoteOnly:1,same:1,different:1})
  const join={op:'join',invite,plan,name:'preview member',...scope}
  await assert.rejects(b.node.control({...join,plan:'00000000-0000-4000-8000-000000000000'}))
  await b.node.control(join)
  assert.deepEqual(a.node.state().requests[0].counts,counts)
  assert.equal(a.node.state().peers.length,0)
  assert.equal((await b.call('bills','list_ledger',{year:2026,month:6})).length,3)
})

test('paired scope expansion needs both devices; replacement, restart, rejection and immediate narrowing', { timeout: 30000 }, async t => {
  let member
  // Close the reopened replica before the device fixture removes its database.
  t.after(() => member?.close())
  const a = await device(t, 'scope-owner'), b = await device(t, 'scope-member')
  a.node.tick = b.node.tick = () => {}
  await pair(a.node, b.node, ['tasks'], false)
  await a.call('bills', 'create_ledger', { name:'Restricted', amount_minor:7, currency:'CNY',
    entry_type:'expense', occurred_at:'2026-06-01T12:00:00+08:00' })
  const bMember = () => a.node.peer(b.node.self)
  const grant = (domains, write) => a.node.control({ op:'grant', id:b.node.self, domains, write })

  await grant(['tasks','calendar'],true)
  await b.node.sync(a.node.self)
  const stale = b.node.state().scopeOffer
  assert.deepEqual(bMember().domains, ['tasks'])
  assert.equal(bMember().write, false)
  await grant(['tasks','bills'],true)
  await b.node.control({ op:'acceptGrant', offer:stale.id })
  const valid = b.node.state().scopeOffer
  assert.notEqual(valid.id, stale.id)
  assert.deepEqual(b.node.state().local, { domains:['tasks'],write:false })
  assert.equal((await b.call('bills', 'list_ledger', {year:2026,month:6})).length, 0)

  // Persist the affirmative local decision while the owner is unavailable. Never pre-grant.
  const saved = { ...a.node.config, op:'start' }
  delete saved.enabled
  await a.node.control({op:'pause'})
  await b.node.control({op:'acceptGrant',offer:valid.id})
  assert.equal(b.node.state().grantDecision.id, valid.id)
  assert.deepEqual(bMember().domains, ['tasks'])
  const bConfig = { ...b.node.config, op:'start' }
  delete bConfig.enabled
  await b.node.control({op:'pause'})
  member = new PeerReplica({file:b.node.file,credential:b.node.credential,worker:b.node.worker,interval:3600000})
  member.tick = () => {}
  await member.control(bConfig)
  await a.node.control(saved)
  await member.sync(a.node.self)
  assert.equal(member.state().scopeOffer, null)
  assert.deepEqual(member.state().local, { domains:['tasks','bills'],write:true })
  assert.equal((await b.call('bills', 'list_ledger', {year:2026,month:6}))[0].name, 'Restricted')

  // Replace all scopes: the removed ones stop immediately; the new domain remains opt-in.
  await grant(['calendar'],false)
  assert.deepEqual(bMember().domains, [])
  assert.equal(bMember().write, false)
  await member.sync(a.node.self)
  const replacement = member.state().scopeOffer
  assert.deepEqual(member.state().local, { domains:[],write:false })
  await member.control({op:'rejectGrant',offer:replacement.id})
  assert.equal(member.state().scopeOffer, null)
  assert.deepEqual(bMember().domains, [])
  await assert.rejects(member.control({op:'acceptGrant',offer:replacement.id}))
})


test('one-click setup prefers an existing private peer network, never an external or container address', () => {
  const nic = address => [{ address, internal:false }]
  const interfaces = {en0:nic('203.0.113.9'), docker0:nic('172.17.0.1'), 'vEthernet (WSL)':nic('172.20.0.1')}
  assert.equal(localNetwork(interfaces).suggestedHost,'127.0.0.1')
  interfaces.WiFi=nic('192.168.1.30')
  assert.equal(localNetwork(interfaces).suggestedHost,'192.168.1.30')
  interfaces.utun4=nic('100.90.80.70')
  const result=localNetwork(interfaces)
  assert.equal(result.suggestedHost,'100.90.80.70')
  assert.ok(result.addresses.includes('203.0.113.9'))
})
