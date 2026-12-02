import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { DatabaseSync } from 'node:sqlite'
import test from 'node:test'
import { BusinessWorker } from '../../packages/dsh-alcor-organizer/src/business.js'
import { ReminderDelivery } from '../../packages/dsh-alcor-organizer/src/reminders.js'

test('item-bound channel reminders survive Apple writes, respect completion and never replay an unknown send', async t => {
  const root = await mkdtemp(join(tmpdir(), 'alcor-channel-reminder-'))
  const worker = new BusinessWorker(root, { worker: new URL('../../packages/dsh-alcor-secretary/business/worker.py', import.meta.url) })
  t.after(async () => { await worker.close(); await rm(root, { recursive:true, force:true }) })
  const call = (domain, method, args = {}, reminders) =>
    worker.call('invoke', { domain, method, arguments: args, request_id: randomUUID(), reminders })
  const bind = (domain, kind, id, document) => worker.call('apple_peer', {
    domain, method: 'apple_bind', args: [kind, id, { ...document, can_modify: true }],
  })
  const at = new Date(Date.now() + 600_000).toISOString()
  const owner = { account: 'dedicated', owner: 'paired', grant: randomUUID() }
  const rules = { wechat: { at, target: owner }, qq: { at: new Date(Date.now() + 800_000).toISOString(), target: owner } }
  const taskArgs = { payload: { title: 'Homework', alarms: [{ offset: -900 }] } }
  await assert.rejects(call('tasks', 'create_todo', taskArgs, rules), /已关联 Apple/)
  assert.deepEqual(await call('tasks', 'list_todos'), [])

  const tasks = (await call('tasks', 'create_category', { payload: { name: 'Fixture list' } })).id
  const calendar = (await call('calendar', 'create_category', { name: 'Fixture calendar' })).id
  await bind('tasks', 'category', tasks, { apple_id: 'reminders' })
  await bind('calendar', 'category', calendar, { apple_id: 'calendar' })
  const task = await call('tasks', 'create_todo', { payload: { ...taskArgs.payload, category_id: tasks } }, rules)
  const event = await call('calendar', 'create_event', { title: 'Appointment', category_id: calendar,
    start_at: at, end_at: new Date(Date.now() + 900_000).toISOString(), alarms: [{ offset: -600 }] }, rules)
  const configuration = (domain, id) => worker.call('channel_reminder_settings', { domain, item_id: id })
  assert.notEqual((await configuration('tasks', task.id))[0].due_at, (await configuration('tasks', task.id))[1].due_at)

  function makeDue(file) {
    const db = new DatabaseSync(join(root, file))
    try {
      const due = db.prepare('UPDATE channel_reminders SET due_at=? WHERE channel=?')
      due.run(new Date(Date.now() - 60_000).toISOString(), 'qq')
      due.run(new Date(Date.now() - 30_000).toISOString(), 'wechat')
    }
    finally { db.close() }
  }
  makeDue('tasks.sqlite3')
  makeDue('calendar.sqlite3')

  const sent = [], diagnostics = []
  let offline = true
  const messages = { sendOwnerReminder: async (channel, target, text, id) => {
    sent.push({ channel, target, text, id })
    if (channel === 'qq') throw Error('transport lost confirmation')
    return { delivery: offline ? 'offline' : 'sent' }
  } }
  const delivery = new ReminderDelivery(worker, {
    send: () => assert.fail('no desktop alert'), channels: () => messages, serialize: work => work(),
    checkApple: async domain => ({ completed: domain === 'tasks' }),
    diagnostic: message => diagnostics.push(message),
  })
  await delivery.tick()
  assert.deepEqual(sent, [], 'an Apple category alone does not confirm the native item')
  await bind('tasks', 'item', task.id, { apple_id: 'native-task', group_id: 'reminders' })
  await bind('calendar', 'item', event.id, { apple_id: 'native-event', group_id: 'calendar' })
  await delivery.tick()
  assert.deepEqual(sent.map(row => row.channel).sort(), ['qq', 'wechat'])
  assert.equal(diagnostics.length, 1, 'a failed attempt does not block the next due reminder')
  assert.deepEqual(sent.map(row => row.target), [owner, owner])
  assert.ok(sent.every(row => row.text === '日程提醒：Appointment'))
  offline = false
  await delivery.tick()
  await delivery.tick()
  assert.equal(sent.length, 3, 'only a known offline attempt can retry')
  assert.equal(sent.at(-1).id, sent.find(row => row.channel === 'wechat').id)
  assert.deepEqual((await configuration('tasks', task.id)).map(row => row.status), ['cancelled', 'cancelled'])
  assert.deepEqual((await configuration('calendar', event.id)).map(row => row.status), ['unknown', 'sent'])

  await call('calendar', 'update_event', { id: event.id, patch: {} }, { wechat: null })
  assert.deepEqual((await configuration('calendar', event.id)).map(row => row.channel), ['qq'])
  assert.deepEqual((await call('calendar', 'get_event', { id: event.id })).alarms, [{ offset: -600 }])
  assert.deepEqual((await call('tasks', 'get_todo', { todo_id: task.id })).alarms, [{ offset: -900 }])
  await delivery.close()
})
