const visiblePresets = new Set(['alcor', 'standard', 'ptc', 'minimal', 'cordis'])

// Both native pickers read this roster. Keep the full registry for old sessions and internal runs.
export function installPresetRoster(ctx) {
  ctx.effect(() => {
    const registry = ctx.agentPresets
    const original = registry.remoteExportList
    const list = async function (...args) {
      const roster = await original.apply(this, args)
      return { ...roster, presets: roster.presets.filter(row => visiblePresets.has(row.id)) }
    }
    registry.remoteExportList = list
    return () => { if (registry.remoteExportList === list) registry.remoteExportList = original }
  })
}
