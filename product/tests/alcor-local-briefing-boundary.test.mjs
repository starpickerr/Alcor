import test from 'node:test'
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { DatabaseSync } from 'node:sqlite'
import { pathToFileURL } from 'node:url'
import { build } from 'esbuild'
import { BusinessWorker } from '../../packages/dsh-alcor-organizer/src/business.js'

async function organizerFor(t) {
  const output = await mkdtemp(join(process.cwd(), '.alcor-briefing-build-'))
  t.after(() => rm(output, { recursive: true, force: true }))
  const file = join(output, 'organizer.mjs')
  await build({ entryPoints: ['packages/dsh-alcor-organizer/src/index.ts'], outfile: file, bundle: true, packages: 'external', format: 'esm', platform: 'node', target: 'node24', logLevel: 'silent' })
  const Organizer = (await import(pathToFileURL(file).href)).default
  return Object.assign(Object.create(Organizer.prototype), { active: true, queue: Promise.resolve() })
}

test('briefing source selection rechecks local settings, external scopes and account availability', async t => {
  const organizer = await organizerFor(t), calls = []
  let groups = { alcor_tasks: true, alcor_bills: false }
  const preferences = [{source:'elearning',accountId:'school'}, ...[1,2,3].map(id=>({source:'email',accountId:`mail-${id}`}))]
  organizer.ctx = { get: () => assert.fail('local selection must not discover external services'), tools: { definitions: () => assert.fail('local selection must not inspect external tools') } }
  organizer.businessWorker = { call: async action => { calls.push(action); if (action === 'source_settings') return preferences; if (action === 'source_group_settings') return groups; assert.fail(`unexpected worker action: ${action}`) } }
  const sources = await organizer.localBriefingSources()
  assert.deepEqual(sources.map(row => row.source), ['alcor_tasks'])
  const authorize = organizer.briefingAuthorization(sources)
  await authorize(); await authorize()
  assert.deepEqual(calls, ['source_settings','source_group_settings','source_settings','source_group_settings','source_settings','source_group_settings'])
  groups = { alcor_tasks: false, alcor_bills: false }
  await assert.rejects(authorize(), /来源已关闭/)
  assert.deepEqual(await organizer.localBriefingSources(), [])

  const school = { source:'elearning', accountId:'school', tool:'mcp__elearning__fetch', method:'fetch', arguments:{} }
  preferences[0] = {...school, arguments:{course_ids:['selected']}}
  groups = {alcor_tasks:false, alcor_bills:false, email:true, elearning:true}
  let connected = true, started
  organizer.ctx = {
    get: key => key === 'alcorElearning' && connected ? {briefingSource:async()=>school, state:async()=>({configured:true,connected:true})} : undefined,
    tools: {
      definitions: () => connected ? ['mcp__elearning__fetch','mcp__email__list_sources','mcp__email__fetch_messages'].map(name=>({name})) : [],
      execute: async ({calls:[call]}) => {
        assert.equal(call.name,'mcp__email__list_sources', 'Discovery must read only metadata')
        return {results:[{result:{isError:false,value:[1,2,3].map(id=>({source:'email',account_id:`mail-${id}`,mailbox_id:`mailbox-${id}`}))}}]}
      },
    },
  }
  organizer.briefingGenerator = {
    start: async input => { started=input; await input.authorize() },
    wait: async id => ({id,body:'Saved external briefing'}),
  }
  const result = await organizer.generateBriefing({date:'2026-11-09',notes:'',requestId:'12345678-1234-5123-8123-123456789abc',trigger:'scheduled'})
  assert.equal(result.body,'Saved external briefing')
  assert.deepEqual(started.sources.map(row=>row.source),['elearning','email','email','email'])
  assert.deepEqual(started.sources[0].arguments,{course_ids:['selected']})
  assert.deepEqual(started.sources.slice(1).map(row=>row.arguments.account_id),['mailbox-1','mailbox-2','mailbox-3'])
  assert.equal(started.trigger,'scheduled')
  groups.email=false
  await assert.rejects(started.authorize(),/来源已关闭/)
  groups.email=true
  await started.authorize()
  preferences[0] = {...school,arguments:{course_ids:['different']}}
  await assert.rejects(started.authorize(),/范围已变化/)
  preferences[0] = {...school,arguments:{course_ids:['selected']}}
  connected=false
  await assert.rejects(started.authorize(),/账号或范围已变化/)
})

test('only a saved scheduler delivery sends the briefing body to the bound owner once per day', async t => {
  const organizer = await organizerFor(t)
  const root = await mkdtemp(join(tmpdir(), 'alcor-briefing-push-'))
  const worker = new BusinessWorker(root, { worker: new URL('../../packages/dsh-alcor-secretary/business/worker.py', import.meta.url) })
  t.after(async () => { await worker.close(); await rm(root, { recursive: true, force: true }) })
  organizer.businessWorker = worker
  const sent = [], warnings = []
  const continuation = []
  let whileSending
  let owner = { grant: randomUUID(), account: 'channel', owner: 'verified-owner' }
  const messages = {
    ownerReminderTarget: channel => channel === 'wechat' ? owner : null,
    sendOwnerReminder: async () => assert.fail('No completion notice instead of a report'),
    sendOwnerBriefing: async (channel, target, body, id, stillEnabled) => {
      sent.push([channel, target, body, id])
      if (stillEnabled) await whileSending?.(stillEnabled)
      return { delivery: 'unknown' }
    },
  }
  organizer.ctx = {
    get: name => name === 'dshMessageChannels' ? messages : undefined,
    schedule: { catalog: async () => [{ lastDelivery: { messageId: 'actual-delivery', targetSessionId: 'automation-session' } }] },
    logger: () => ({ warn: value => warnings.push(value) }),
  }
  organizer.startBriefing = async () => {}
  const input = { requestId: randomUUID(), parentSessionId: 'automation-session', date:'2026-12-02', notes:'', trigger:'scheduled' }
  const record = { date: '2026-12-03', body: '## Private report content\n\n- Complete this task.' }
  organizer.briefingGenerator = { wait: async () => record }
  const scheduled = (args = input, ids = ['actual-delivery']) => organizer.generateScheduledBriefing(args, ids)
  const settings = (args = {}) => organizer.business({ domain: 'briefing', method: 'push_settings', arguments: args })
  await assert.rejects(settings(), /所有者/)
  await scheduled()
  assert.equal(sent.length, 0, 'default off')
  const { signal } = new AbortController()
  organizer.ctx.invocation = { signal, peer: { signal, principal: { kind: 'owner' } } }
  assert.deepEqual(await settings(), { channel: null, grants: { wechat: owner.grant, qq: null } })
  const generation = (args = {}) => organizer.business({ domain: 'briefing', method: 'generation_settings', arguments: args })
  const push = { channel: 'wechat', grant: owner.grant }
  await assert.rejects(generation({ preferences: { time_zone: 'Invalid/Timezone' }, selection: push }), /无效的简报时区/)
  assert.equal((await settings()).channel, null)
  const projection = new DatabaseSync(join(root, 'projection.sqlite3'))
  try {
    projection.prepare('INSERT INTO settings VALUES (?, ?)').run('briefing_push', JSON.stringify({ channel: 'wechat', target: owner }))
  } finally { projection.close() }
  await worker.call('invoke', { domain: 'briefing', method: 'update_preferences', arguments: { payload: { time_zone: 'Asia/Shanghai' } } })
  assert.equal((await generation()).preferences.time_zone, 'Asia/Shanghai')
  assert.equal((await generation()).channel, 'wechat', 'preserve the existing 0.1.180 selection')
  await assert.rejects(settings({ selection: { channel: 'wechat', grant: randomUUID() } }), /授权已变化/)
  await generation({ preferences: { time_zone: 'Asia/Tokyo' }, selection: push })
  assert.equal((await generation()).preferences.time_zone, 'Asia/Tokyo')
  assert.equal((await settings()).channel, 'wechat')
  assert.equal(Object.hasOwn(await worker.call('invoke', { domain: 'briefing', method: 'get_preferences' }), '_channel_push'), false)
  const availableSender = messages.sendOwnerBriefing
  delete messages.sendOwnerBriefing
  assert.equal((await generation()).requiresChannelUpdate, true)
  await scheduled()
  assert.equal(sent.length, 0, 'older channel releases cannot send a substitute notice')
  messages.sendOwnerBriefing = availableSender
  await organizer.generateBriefing(input)
  await scheduled(input, ['schedule-change-notice'])
  await scheduled({ ...input, parentSessionId: 'other-session' })
  assert.equal(sent.length, 0, 'caller trigger or non-delivery scheduler messages do not authorize pushes')

  let finish
  organizer.briefingGenerator.wait = () => new Promise(resolve => { finish = resolve })
  whileSending = async stillEnabled => {
    continuation.push(stillEnabled())
    await generation({ preferences: { time_zone: 'Asia/Shanghai' } })
    continuation.push(stillEnabled())
    await settings({ selection: null })
    continuation.push(stillEnabled())
    await settings({ selection: push })
    continuation.push(stillEnabled())
  }
  const pending = scheduled()
  await Promise.resolve()
  await Promise.resolve()
  assert.equal(sent.length, 0, 'must not send before the save completes')
  finish(record)
  assert.deepEqual(await pending, record)
  assert.deepEqual(sent, [['wechat', owner, record.body, input.requestId]])
  assert.deepEqual(continuation, [true, true, false, false], 'turning off push stops the in-flight document, and re-enabling only applies to later runs')
  assert.equal(warnings.length, 1, 'unknown delivery is isolated from successful generation')

  organizer.briefingGenerator.wait = async () => record
  await scheduled({ ...input, requestId: randomUUID(), date: record.date })
  assert.equal(sent.length, 1, 'unknown deliveries never retry, even on a different run for the same saved day')
  owner = { ...owner, grant: randomUUID() }
  organizer.briefingGenerator.wait = async () => ({ ...record, date: '2026-12-04' })
  await scheduled()
  assert.equal(sent.length, 1, 'owner grant rotation requires deliberate re-selection')
  const asAgent = async (args, authorized = true) => organizer.briefingPushForAgent(args, () => authorized)
  await assert.rejects(asAgent({ channel: null }, false), /主人/)
  await assert.rejects(asAgent({ channel: 'qq' }), /授权/)
  await assert.rejects(asAgent({ channel: 'wechat', recipient: 'not-the-owner' }), /recipient/)
  assert.deepEqual(await asAgent({ channel: 'wechat' }), { channel: 'wechat' })
  assert.deepEqual(await asAgent({ channel: null }), { channel: null })
  assert.equal((await settings()).channel, null)

  organizer.briefingGenerator.wait = async () => { throw Error('generation failed') }
  await assert.rejects(scheduled(), /generation failed/)
  assert.equal(sent.length, 1)
})
