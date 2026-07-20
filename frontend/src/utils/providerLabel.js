export function providerLabel(provider) {
  if (!provider) return ''
  return provider === 'tcgplayer' ? 'TCGplayer' : provider
}
