import { execFileSync } from 'node:child_process'
import test from 'node:test'
import { python as testPython } from './platform-python.mjs'

test('peer journal converges, resumes and preserves real owner data', () => {
  execFileSync(testPython, ['-B', 'product/tests/peer-sync-core.py'], { stdio: 'pipe' })
})
