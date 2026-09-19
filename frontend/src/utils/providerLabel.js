const LABELS = {
  tcgplayer: 'TCGplayer',
  'ptcg-chs': 'PTCG-CHS-Datasets',
}

export function providerLabel(provider) {
  if (!provider) return ''
  return LABELS[provider] || provider
}
