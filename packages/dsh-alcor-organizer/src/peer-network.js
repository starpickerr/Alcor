// TLS is restricted to an explicitly selected interface address. Iroh owns WAN path discovery.
import { createPrivateKey, createPublicKey, KeyObject, sign, verify, webcrypto } from 'node:crypto'
import { once } from 'node:events'
import { isIP } from 'node:net'
import { createServer, connect } from 'node:tls'

const MAX_BYTES = 8 * 1024 * 1024
const MAX_ACTIVE = 16
const TIMEOUT = 30000
const ALPN = 'alcor-peer/1'
const PREFIX = 'alcor-peer1.'
const CHUNK = 32 * 1024

function concreteIP(ip) {
  return typeof ip === 'string' && !ip.includes('%') && isIP(ip) && ip !== '0.0.0.0' && ip !== '::'
}

function validPort(port) {
  return Number.isInteger(port) && port > 0 && port <= 65535
}

function relayUrl(value) {
  if (!value) return null
  if (typeof value !== 'string' || value.length > 512) throw new Error('无效中继地址。')
  const url = new URL(value)
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash || url.pathname !== '/') {
    throw new Error('中继必须使用 HTTPS 服务地址。')
  }
  return url.href
}

function socketAddress(host, port) {
  return isIP(host) === 6 ? '[' + host + ']:' + port : host + ':' + port
}

function validSocket(value) {
  if (typeof value !== 'string') return false
  const match = /^(?:\[([^\]]+)\]|([^:]+)):(\d{1,5})$/.exec(value)
  return Boolean(match && concreteIP(match[1] || match[2]) && validPort(Number(match[3])))
}

function decode(address) {
  if (typeof address !== 'string' || address.length > 8192 || !address.startsWith(PREFIX)) throw new Error('无效设备地址。')
  const encoded = address.slice(PREFIX.length)
  if (!/^[A-Za-z0-9_-]+$/.test(encoded)) throw new Error('无效设备地址。')
  const raw = Buffer.from(encoded, 'base64url')
  if (raw.toString('base64url') !== encoded) throw new Error('无效设备地址。')
  const data = JSON.parse(raw.toString())
  if (!data || Object.keys(data).sort().join(',') !== 'direct,host,id,port,relay'
      || typeof data.id !== 'string' || !/^[a-f0-9]{64}$/.test(data.id) || !concreteIP(data.host)
      || !validPort(data.port) || !Array.isArray(data.direct) || data.direct.length > 16
      || !data.direct.every(validSocket) || (data.relay !== null && typeof data.relay !== 'string')) {
    throw new Error('无效设备地址。')
  }
  data.relay = relayUrl(data.relay)
  return data
}

function ticket(id, host, port, direct, relay) {
  return PREFIX + Buffer.from(JSON.stringify({ id, host, port, direct, relay })).toString('base64url')
}

export const addressId = address => decode(address).id
export const addressHasRelay = address => Boolean(decode(address).relay)

function frame(value) {
  const payload = Buffer.from(JSON.stringify(value))
  if (!payload.length || payload.length > MAX_BYTES) throw new Error('同步消息过大。')
  const size = Buffer.alloc(4)
  size.writeUInt32BE(payload.length)
  return Buffer.concat([size, payload])
}

function checkSize(size) {
  if (!size || size > MAX_BYTES) throw new Error('无效同步消息长度。')
}

async function reply(handle, id, request) {
  try { return { ok: true, body: await handle(id, request) } }
  catch { return { ok: false } }
}

function unpack(packet) {
  if (!packet || packet.ok !== true || !Object.hasOwn(packet, 'body')) throw new Error('对端拒绝了同步请求。')
  return packet.body
}

function publicId(publicKey) {
  if (publicKey?.asymmetricKeyType !== 'ed25519') throw new Error('对端未提供设备身份证明。')
  return Buffer.from(publicKey.export({ format: 'jwk' }).x, 'base64url').toString('hex')
}

// UUID-derived private X.509 extension: DER OCTET STRING(device Ed25519 key || signature).
const deviceBindingOid = '2.25.264409681730234074578055364618113043731'
const tlsKeyContext = Buffer.from('alcor-peer/tls-p256/device-binding/v1\0')

async function tlsCredentials(seed) {
  await import('reflect-metadata')
  const { Extension, X509Certificate, X509CertificateGenerator } = await import('@peculiar/x509')
  const pkcs8 = Buffer.concat([Buffer.from('302e020100300506032b657004220420', 'hex'), seed])
  const deviceKey = createPrivateKey({ key: pkcs8, format: 'der', type: 'pkcs8' })
  const id = publicId(createPublicKey(deviceKey))

  // Electron's BoringSSL supports P-256, not Ed25519, for mutual TLS certificate authentication.
  const keys = await webcrypto.subtle.generateKey({name:'ECDSA', namedCurve:'P-256'}, true, ['sign', 'verify'])
  const spki = Buffer.from(await webcrypto.subtle.exportKey('spki', keys.publicKey))
  const signature = sign(null, Buffer.concat([tlsKeyContext, spki]), deviceKey)
  const extension = new Extension(deviceBindingOid, false, Buffer.concat([Buffer.from([4, 96]), Buffer.from(id, 'hex'), signature]))
  const cert = await X509CertificateGenerator.createSelfSigned({
    name: 'CN=Alcor peer', keys, signingAlgorithm: {name:'ECDSA', hash:'SHA-256'}, extensions:[extension],
  }, webcrypto)

  function peerId(socket) {
    if (socket.alpnProtocol !== ALPN) throw new Error('不支持的同步协议。')
    const peerCert = socket.getPeerX509Certificate()
    const key = peerCert?.publicKey
    if (!key || key.asymmetricKeyType !== 'ec' || key.asymmetricKeyDetails.namedCurve !== 'prime256v1'
        || peerCert.raw.length > 16384) throw new Error('对端未提供有效的设备证书。')
    const attestations = new X509Certificate(peerCert.raw).extensions.filter(e => e.type === deviceBindingOid)
    const binding = attestations.length === 1 && Buffer.from(attestations[0].value)
    if (!binding || binding.length !== 98 || binding[0] !== 4 || binding[1] !== 96) throw new Error('对端缺少设备身份签名。')
    const rawId = binding.subarray(2, 34)
    const device = createPublicKey({key: Buffer.concat([Buffer.from('302a300506032b6570032100','hex'), rawId]), type:'spki', format:'der'})
    const signedKey = Buffer.concat([tlsKeyContext, key.export({type:'spki', format:'der'})])
    if (!verify(null, signedKey, device, binding.subarray(34))) throw new Error('设备身份签名不匹配。')
    return rawId.toString('hex')
  }

  return { id, peerId, options: {
    key: KeyObject.from(keys.privateKey).export({type:'pkcs8', format:'pem'}), cert: cert.toString('pem'),
    minVersion: 'TLSv1.3', maxVersion: 'TLSv1.3', ALPNProtocols: [ALPN],
    // TLS verifies possession of the session key; peerId authenticates its application identity.
    rejectUnauthorized: false,
  } }
}

async function readSocket(socket) {
  const parts = []
  let size = 0
  let header = Buffer.alloc(0)
  let want
  for await (let chunk of socket.iterator({ destroyOnReturn: false })) {
    if (want === undefined) {
      const take = Math.min(4 - header.length, chunk.length)
      header = Buffer.concat([header, chunk.subarray(0, take)])
      chunk = chunk.subarray(take)
      if (header.length < 4) continue
      want = header.readUInt32BE()
      checkSize(want)
    }
    size += chunk.length
    if (size > want) throw new Error('同步消息超出声明长度。')
    parts.push(chunk)
    if (size === want) return JSON.parse(Buffer.concat(parts).toString())
  }
  throw new Error('同步连接提前关闭。')
}

async function directNetwork({ seed, host, port, handle }) {
  const { id, peerId, options } = await tlsCredentials(seed)
  const sockets = new Set()
  const shutdown = new AbortController()
  let closed = false
  function track(socket) {
    sockets.add(socket)
    const timer = setTimeout(() => socket.destroy(new Error('同步连接超时。')), TIMEOUT)
    socket.on('error', () => {})
    socket.once('close', () => { clearTimeout(timer); sockets.delete(socket) })
  }
  const server = createServer({ ...options, requestCert: true, handshakeTimeout: TIMEOUT }, async socket => {
    try {
      const sender = peerId(socket)
      const request = await readSocket(socket)
      if (closed || socket.destroyed) return
      socket.end(frame(await reply(handle, sender, request)))
    } catch { socket.destroy() }
  })
  server.maxConnections = MAX_ACTIVE
  server.on('connection', track)
  server.listen({ host, port, ipv6Only: isIP(host) === 6 })
  await once(server, 'listening')
  const bound = server.address()
  return {
    id, address: () => ticket(id, host, bound.port, [], null),
    async request(address, message) {
      const remote = decode(address)
      if (closed || sockets.size >= MAX_ACTIVE || isIP(remote.host) !== isIP(host)) throw new Error('当前网络不能连接该设备地址。')
      const data = frame(message)
      const socket = connect({ ...options, host: remote.host, port: remote.port, localAddress: host, family: isIP(host) })
      track(socket)
      try {
        await once(socket, 'secureConnect', { signal: shutdown.signal })
        if (peerId(socket) !== remote.id) throw new Error('对端设备公钥不匹配。')
        socket.write(data)
        return { body: unpack(await readSocket(socket)), route: 'network' }
      } finally { socket.destroy() }
    },
    async close() {
      if (closed) return
      closed = true
      shutdown.abort()
      const done = new Promise(resolve => server.close(resolve))
      for (const socket of sockets) socket.destroy()
      await done
    },
  }
}

async function sendQuic(stream, data) {
  for (let i = 0; i < data.length; i += CHUNK) {
    await stream.writeAll(Array.from(data.subarray(i, i + CHUNK)))
  }
  await stream.finish()
}

async function readQuic(stream) {
  const size = Buffer.from(await stream.readExact(4)).readUInt32BE()
  checkSize(size)
  const bytes = Buffer.alloc(size)
  for (let i = 0; i < size; i += CHUNK) {
    Buffer.from(await stream.readExact(Math.min(CHUNK, size - i))).copy(bytes, i)
  }
  return JSON.parse(bytes.toString())
}

function quicRoute(connection) {
  const selected = connection.paths().find(path => path.isSelected)
  return selected?.isRelay ? 'relay' : selected?.isIp ? 'direct' : 'unknown'
}

async function irohNetwork({ seed, host, port, relay, handle }) {
  const { Endpoint, RelayMode, EndpointAddr, EndpointId } = await import('@number0/iroh')
  const custom = relayUrl(relay)
  const config = Endpoint.builder()
  if (custom) {
    config.applyMinimal()
    config.relayMode(RelayMode.customFromUrls([custom]))
  } else {
    config.applyN0()
  }
  config.secretKey(Array.from(seed))
  const alpn = Array.from(Buffer.from(ALPN))
  config.alpns([alpn])
  config.bindAddr(socketAddress(host, port))
  const endpoint = await config.bind()
  const id = Buffer.from(endpoint.id().toBytes()).toString('hex')
  const bound = endpoint.boundSockets().find(addr => addr.startsWith(socketAddress(host, '')))
  const boundPort = Number(bound?.slice(bound.lastIndexOf(':') + 1)) || port
  const relays = new Set(custom ? [custom] : RelayMode.defaultMode().relayMap().urls().map(relayUrl))
  let closed = false
  let active = 0

  async function session(connecting, use) {
    active++
    let connection, expired = false, timer
    const work = async () => {
      connection = await connecting()
      try {
        if (expired || closed) throw new Error('同步连接已关闭。')
        return await use(connection, () => !expired && !closed)
      } finally { connection.close(0n, []) }
    }
    try {
      return await Promise.race([work(), new Promise((_, reject) => {
        timer = setTimeout(() => {
          expired = true
          connection?.close(1n, [])
          reject(new Error('同步连接超时。'))
        }, TIMEOUT)
      })])
    } finally { clearTimeout(timer); active-- }
  }

  async function listen() {
    while (!closed) {
      const incoming = await endpoint.acceptNext()
      if (!incoming) break
      if (active >= MAX_ACTIVE || closed) { await incoming.refuse(); continue }
      void session(async () => (await incoming.accept()).connect(), async (connection, live) => {
        const stream = await connection.acceptBi()
        const request = await readQuic(stream.recv)
        if (!live()) return
        const response = await reply(handle, Buffer.from(connection.remoteId().toBytes()).toString('hex'), request)
        await sendQuic(stream.send, frame(response))
        // Do not close the QUIC connection until the peer acknowledges delivery.
        await stream.send.stopped()
      }).catch(() => {})
    }
  }
  const listener = listen()
  listener.catch(() => {})
  return {
    id,
    relayReady: () => Boolean(endpoint.addr().relayUrl()),
    address() {
      const addr = endpoint.addr()
      return ticket(id, host, boundPort, addr.directAddresses().filter(validSocket).slice(0, 16), addr.relayUrl())
    },
    async request(address, message) {
      const remote = decode(address)
      if (closed || active >= MAX_ACTIVE) throw new Error('同步连接暂不可用。')
      const target = EndpointId.fromBytes(Array.from(Buffer.from(remote.id, 'hex')))
      const allowedRelay = relays.has(remote.relay) ? remote.relay : custom
      const direct = [...new Set([socketAddress(remote.host, remote.port), ...remote.direct])]
      const addr = new EndpointAddr(target, allowedRelay, direct)
      const data = frame(message)
      return session(() => endpoint.connect(addr, alpn), async connection => {
        if (!target.equals(connection.remoteId())) throw new Error('对端设备公钥不匹配。')
        const stream = await connection.openBi()
        await sendQuic(stream.send, data)
        return { body: unpack(await readQuic(stream.recv)), route: quicRoute(connection) }
      })
    },
    async close() { closed = true; await endpoint.close(); await listener },
  }
}

export async function openPeerNetwork(options) {
  const { seed, host, port, handle, mode } = options
  if (!Buffer.isBuffer(seed) || seed.length !== 32 || !concreteIP(host) || !Number.isInteger(port)
      || port < 0 || port > 65535 || typeof handle !== 'function') throw new Error('无效同步网络设置。')
  if (mode === 'network' && !options.relay) return directNetwork(options)
  if (mode === 'iroh') return irohNetwork(options)
  throw new Error('未知同步网络模式。')
}
