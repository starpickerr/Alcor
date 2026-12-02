import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'
import { createConnection } from 'node:net'
import { networkInterfaces } from 'node:os'
import { once } from 'node:events'
import test from 'node:test'
import { openPeerNetwork, addressId } from '../../packages/dsh-alcor-organizer/src/peer-network.js'

const seed = () => randomBytes(32)
const prefix = 'alcor-peer1.'
const contents = ticket => JSON.parse(Buffer.from(ticket.slice(prefix.length), 'base64url'))
const ticketFor = obj => prefix + Buffer.from(JSON.stringify(obj)).toString('base64url')
const config = { host: '127.0.0.1', port: 0, handle: async (_id, message) => message }
const privateRelay = 'https://127.0.0.1:1/'
const body = { text: 'x'.repeat(2 * 1024 * 1024 + 3) }

for (const mode of ['network', 'iroh']) {
  test(mode + ' exchanges a bounded, authenticated multi-MiB RPC', {timeout: 30000}, async t => {
    const cfg = { ...config, mode, ...(mode === 'iroh' && { relay: privateRelay }) }
    const a = await openPeerNetwork({ ...cfg, seed: seed() })
    t.after(() => a.close())
    const b = await openPeerNetwork({ ...cfg, seed: seed(), handle: async (sender, data) => {
      assert.equal(sender, a.id)
      return data
    } })
    t.after(() => b.close())
    assert.equal(addressId(b.address()), b.id)
    if (mode === 'iroh') {
      assert.equal(b.relayReady(), false)
      assert.equal(contents(b.address()).relay, null)
    }
    const received = await a.request(b.address(), body)
    assert.equal(received.route, mode === 'network' ? 'network' : 'direct')
    assert.equal(received.body.text, body.text)
    await assert.rejects(a.request(b.address(), { s: 'x'.repeat(8 * 1024 * 1024) }))
  })
}

test('direct mode pins the peer public key, binds one IP and closes pending requests', async () => {
  let calls = 0
  const key = seed()
  const local = await openPeerNetwork({ ...config, seed: key, mode: 'network' })
  const remote = await openPeerNetwork({ ...config, seed: seed(), mode: 'network', handle: async () => { calls++; return 1 } })
  try {
    const address = contents(remote.address())
    await assert.rejects(local.request(ticketFor({ ...address, id: local.id }), { private: 'not sent' }), /公钥不匹配/)
    assert.equal(calls, 0)
    const other = Object.values(networkInterfaces()).flat().find(v => v && v.family === 'IPv4' && !v.internal)
    if (other) {
      const socket = createConnection({ host: other.address, port: address.port })
      try { await assert.rejects(once(socket, 'connect')) } finally { socket.destroy() }
    }
    const { port } = contents(local.address())
    await local.close()
    const quic = await openPeerNetwork({ ...config, port, seed: key, mode: 'iroh', relay: privateRelay })
    try { assert.equal(addressId(quic.address()), local.id) } finally { await quic.close() }
    await assert.rejects(local.request(remote.address(), {}), /不能连接/)
  } finally { await local.close(); await remote.close() }
})

test('TLS identity survives a fresh P-256 certificate without a new device key', async t => {
  const device = seed()
  const local = await openPeerNetwork({ ...config, mode:'network', seed:seed() })
  t.after(() => local.close())
  const first = await openPeerNetwork({ ...config, mode:'network', seed:device })
  const address = first.address()
  const port = contents(address).port
  assert.equal((await local.request(address, {n:1})).body.n, 1)
  await first.close()
  const restarted = await openPeerNetwork({ ...config, mode:'network', seed:device, port })
  t.after(() => restarted.close())
  assert.equal(restarted.address(), address)
  assert.equal((await local.request(address, {n:2})).body.n, 2)
})

test('rejects unbounded or malformed tickets, wildcard binds and unsupported relay schemes', async () => {
  const address = { host: '127.0.0.1', port: 42, id: 'ab'.repeat(32), direct: [], relay: null }
  for (const patch of [{ port: -1 }, { direct: ['localhost:42'] }, { relay: 'http://peer.test/' }, { host: '0.0.0.0' }, { extra: 'field' }]) {
    assert.throws(() => addressId(ticketFor({ ...address, ...patch })))
  }
  assert.throws(() => addressId(prefix + 'x'.repeat(9000)))
  await assert.rejects(openPeerNetwork({ ...config, host: '::', seed: seed(), mode: 'network' }))
})
