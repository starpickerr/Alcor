import test from 'node:test'
import assert from 'node:assert/strict'
import { installPresetRoster } from '../../packages/dsh-alcor-secretary/src/session-presets.js'

test('both native preset menus see only Alcor and stock modes, without unregistering saved presets', async () => {
  const presets = ['alcor', 'standard', 'ptc', 'minimal', 'cordis', 'stella', 'alcor-briefing',
    'stella-briefing', 'dsh-message-channel-chat', 'other-custom'].map(id => ({ id, isDefault: id === 'alcor' }))
  const original = async () => ({ presets })
  const registry = { remoteExportList: original, resolve: id => presets.find(item => item.id === id) }
  let dispose
  installPresetRoster({ agentPresets: registry, effect: setup => { dispose = setup() } })
  assert.deepEqual(await registry.remoteExportList(), { presets: presets.slice(0, 5) })
  assert.equal(registry.resolve('alcor-briefing').id, 'alcor-briefing')
  assert.equal(registry.resolve('stella').id, 'stella')
  dispose()
  assert.equal(registry.remoteExportList, original)
})
