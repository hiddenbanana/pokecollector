import { describe, it, expect } from 'vitest'
import { providerLabel } from './providerLabel'

describe('providerLabel', () => {
  it('maps tcgplayer to the TCGplayer brand label', () => {
    expect(providerLabel('tcgplayer')).toBe('TCGplayer')
  })
  it('passes through an unknown provider unchanged', () => {
    expect(providerLabel('cardmarket')).toBe('cardmarket')
  })
  it('returns empty string for falsy provider', () => {
    expect(providerLabel(null)).toBe('')
    expect(providerLabel(undefined)).toBe('')
    expect(providerLabel('')).toBe('')
  })
  it('maps ptcg-chs to the PTCG-CHS-Datasets label', () => {
    expect(providerLabel('ptcg-chs')).toBe('PTCG-CHS-Datasets')
  })
})
