import {test} from 'node:test'
import assert from 'node:assert/strict'
test('native rc.2 workspace receives its public section scroller hook', async () => {
  const {sharedWorkspaceSlot,sharedWorkspaceContext}=await import('../../packages/dsh-alcor-secretary/src/shared-workspace.js')
  const hook=sharedWorkspaceSlot.inject.hooks.sectionScroller({},sharedWorkspaceContext)
  assert.equal(typeof hook,'function')
  assert.equal(typeof hook().bindScrollerRef,'function')
  assert.strictEqual(hook(),hook())
  const legacyHook=sharedWorkspaceSlot.inject.hooks.sectionScroller({})
  assert.equal(typeof legacyHook().bindScrollerRef,'function')
})
