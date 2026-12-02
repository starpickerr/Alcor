import test from 'node:test'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { fileURLToPath } from 'node:url'
import { python } from './platform-python.mjs'

test('peer task and calendar adapters preserve business facts without replaying external effects', async () => {
  await promisify(execFile)(python, [fileURLToPath(new URL('./peer-organizer.py', import.meta.url))])
})
