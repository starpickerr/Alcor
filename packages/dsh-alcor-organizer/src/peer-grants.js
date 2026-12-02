// An expansion is an offer, not a grant. Only a reply from the authenticated target can publish it.
import { randomBytes } from 'node:crypto'
import { scopeOffer } from './peer-schema.js'

const scopes = ({ domains, write }) => ({ domains, write })
const offerKey = id => 'offered:' + id
const receiptKey = id => 'grant-receipt:' + id
const same = (a, b) => a.write === b.write && a.domains.length === b.domains.length && a.domains.every(d => b.domains.includes(d))

export function intersection(a, b) {
  const domains = a.domains.filter(d => b.domains.includes(d))
  return { domains, write: domains.length > 0 && a.write && b.write }
}

function atomic(peer, fn) {
  const prior = peer.membership, caps = peer.caps
  peer.db.exec('BEGIN IMMEDIATE')
  try { fn(); peer.db.exec('COMMIT') }
  catch (error) {
    peer.db.exec('ROLLBACK')
    peer.membership = prior
    peer.caps = caps
    throw error
  }
}

export const offeredTo = (peer, id) => peer.read(offerKey(id)) || null
export const received = peer => peer.read('scope-offer') || null
export const decision = peer => peer.read('scope-decision') || undefined

export function change(peer, req) {
  peer.admin()
  const member = peer.peer(req.id)
  if (!member || req.id === peer.self) throw new Error('无法更改本设备授权。')
  atomic(peer, () => {
    let members, offer = null
    if (req.op === 'revoke') {
      members = peer.roster().members.filter(m => m.id !== req.id)
    } else {
      const retained = intersection(member, req)
      members = peer.roster().members.map(m => m.id === req.id ? { ...m, ...retained } : m)
      if (!same(retained, req)) offer = {
        id: randomBytes(16).toString('hex'), owner: peer.self, dataset: peer.roster().dataset, member: req.id, ...scopes(req),
      }
    }
    peer.store(offerKey(req.id), offer)
    // Keep the previous answer across a replacement offer: its response may still be in flight.
    if (req.op === 'revoke') peer.store(receiptKey(req.id), null)
    peer.publish(members)
  })
}

export function choose(peer, req) {
  const offer = received(peer)
  if (!offer || req.offer !== offer.id || offer.member !== peer.self || offer.dataset !== peer.roster().dataset ||
      offer.owner !== peer.roster().owner || !peer.peer(peer.self)) throw new Error('申请已变化，请刷新授权。')
  const previous = decision(peer)
  if (previous && (previous.id !== req.offer || previous.accept !== (req.op === 'acceptGrant'))) {
    throw new Error('已记录本机选择，正在等待管理员设备确认。')
  }
  peer.store('scope-decision', { id: req.offer, accept: req.op === 'acceptGrant' })
}

export function ownerReply(peer, sender, answer) {
  peer.admin()
  const offer = offeredTo(peer, sender)
  if (offer && offer.id === answer?.id && peer.peer(sender)) atomic(peer, () => {
    if (offer.owner !== peer.self || offer.dataset !== peer.roster().dataset || offer.member !== sender) {
      throw new Error('授权申请不属于当前同步组。')
    }
    const members = peer.roster().members.map(m => answer.accept && m.id === sender ? { ...m, ...scopes(offer) } : m)
    peer.publish(members)
    peer.store(offerKey(sender), null)
    peer.store(receiptKey(sender), { id: offer.id, accept: answer.accept })
  })
  return { grantOffer: offeredTo(peer, sender), grantReceipt: peer.read(receiptKey(sender)) || null }
}

export function processReply(peer, reply) {
  const raw = reply.grantOffer
  if (raw === undefined || reply.roster.body.version !== peer.roster().version) return
  const offer = raw === null ? null : scopeOffer.parse(raw)
  if (offer && (offer.owner !== peer.roster().owner || offer.dataset !== peer.roster().dataset || offer.member !== peer.self)) {
    throw new Error('授权申请不属于当前设备。')
  }
  const previous = received(peer)
  if (previous?.id === offer?.id) return
  const answer = decision(peer)
  const receipt = reply.grantReceipt
  atomic(peer, () => {
    if (previous && answer?.id === previous.id && answer.accept && receipt?.id === answer.id && receipt.accept === true) {
      peer.caps = intersection(previous, peer.peer(peer.self))
      peer.store('caps', peer.caps)
      peer.db.exec('DELETE FROM cursors')
    }
    peer.store('scope-decision', null)
    peer.store('scope-offer', offer)
  })
}
