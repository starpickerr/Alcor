import publicNames from './package-names.json' with { type: 'json' }

const legacy = new Map([['dsh-message-channel', publicNames['message-channel']]])
for (const [key, name] of Object.entries(publicNames)) {
  if (key === 'message-channel') continue
  legacy.set('@alcor/' + key, name)
  legacy.set('@stella/' + key, name)
}

export const canonicalPackage = name => legacy.get(name) ?? name
