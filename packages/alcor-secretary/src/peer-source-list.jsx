import React, { useEffect, useState } from 'react'

const statuses = { todo: '未完成', in_progress: '进行中', waiting: '等待中', blocked: '受阻', completed: '已完成', cancelled: '已取消' }

export function PeerSourceList({ api, domain, reloadKey }) {
  const [items, setItems] = useState([])
  const [error, setError] = useState(false)
  useEffect(() => {
    if (!api?.peerSources) return
    let disposed = false
    let sequence = 0
    async function refresh() {
      const request = ++sequence
      try {
        const rows = await api.peerSources({ domain })
        if (!disposed && request === sequence) { setItems(rows); setError(false) }
      } catch {
        if (!disposed && request === sequence) setError(true)
      }
    }
    void refresh()
    window.addEventListener('focus', refresh)
    return () => { disposed = true; window.removeEventListener('focus', refresh) }
  }, [api, domain, reloadKey])
  if (!items.length && !error) return null
  return <section className="alcor-peer-sources" aria-label="其他设备的只读来源">
    <h3>其他设备的只读来源{items.length ? ` · ${items.length}` : ''}</h3>
    {error && <p role="status">未能刷新只读来源。</p>}
    <ul>{items.map(item => <li key={item.id}>
      <strong>{item.title}</strong>
      <small>{[item.source, '设备 ' + item.id.split(':')[1].slice(0, 8), item.category, item.when, statuses[item.status] ?? item.status].filter(Boolean).join(' · ')}</small>
      {item.details && <p>{item.details}</p>}
    </li>)}</ul>
  </section>
}
