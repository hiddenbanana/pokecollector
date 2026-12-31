import clsx from 'clsx'
import { useSettings } from '../contexts/SettingsContext'
import { tcgdexLanguageLabel } from '../utils/tcgdexLanguages'
import { providerLabel } from '../utils/providerLabel'
import { getCardFallbackQuote } from '../utils/prices'

const sourceLabel = (lang) => (lang ? tcgdexLanguageLabel(lang) : '')

export default function FallbackBadges({ card, className = '', compact = false, variant = 'default' }) {
  const { t, pricePrimaryField } = useSettings()
  if (!card) return null
  const dataLang = card.data_source_lang
  const tcgplayer = getCardFallbackQuote(card, pricePrimaryField).source === 'tcgplayer'
  const priceLang = tcgplayer ? 'en' : card.price_source_lang
  const priceLabel = tcgplayer ? 'TCGplayer (EN)' : sourceLabel(priceLang)
  const imageLang = card.image_source_lang
  const hasCustomImage = Boolean(card.custom_image_url_override || card.custom_image_url) && !(card.images_small || card.images_large || card.images?.small || card.images?.large || card.image)
  const provider = card.data_source_provider
  if (!dataLang && !priceLang && !imageLang && !hasCustomImage && !provider) return null

  const overlay = variant === 'overlay'
  const baseClass = compact
    ? 'inline-flex min-h-[16px] items-center justify-center rounded px-1.5 py-0.5 text-[9px] leading-none'
    : 'inline-flex min-h-[18px] items-center justify-center rounded-full px-1.5 py-0.5 text-[10px] leading-none'
  const badgeClass = (tone) => clsx(
    baseClass,
    'font-bold whitespace-nowrap',
    overlay && 'shadow-[0_1px_3px_rgba(0,0,0,0.85)] backdrop-blur-xs',
    tone === 'data' && (overlay
      ? 'bg-purple-950/95 text-purple-50 border border-purple-200/80'
      : 'bg-purple-500/15 text-purple-300 border border-purple-500/30'),
    tone === 'price' && (overlay
      ? 'bg-amber-950/95 text-amber-50 border border-amber-200/80'
      : 'bg-amber-500/15 text-amber-300 border border-amber-500/30'),
    tone === 'image' && (overlay
      ? 'bg-sky-950/95 text-sky-50 border border-sky-200/80'
      : 'bg-sky-500/15 text-sky-300 border border-sky-500/30'),
    tone === 'customImage' && (overlay
      ? 'bg-violet-950/95 text-violet-50 border border-violet-200/80'
      : 'bg-violet-500/15 text-violet-300 border border-violet-500/30'),
    tone === 'provider' && (overlay
      ? 'bg-emerald-950/95 text-emerald-50 border border-emerald-200/80'
      : 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30'),
  )
  const dotClass = (tone) => clsx(
    'mr-1 inline-block h-1.5 w-1.5 shrink-0 rounded-full',
    tone === 'data' && 'bg-purple-300',
    tone === 'price' && 'bg-amber-300',
    tone === 'image' && 'bg-sky-300',
    tone === 'customImage' && 'bg-violet-300',
    tone === 'provider' && 'bg-emerald-300',
  )

  return (
    <div className={clsx('flex flex-wrap items-center gap-1', className)}>
      {dataLang && (
        <span
          className={badgeClass('data')}
          title={t('fallback.dataFrom').replace('{lang}', sourceLabel(dataLang))}
        >
          <span className={dotClass('data')} aria-hidden />
          {t('fallback.data')} {sourceLabel(dataLang)}
        </span>
      )}
      {provider && (
        <span
          className={badgeClass('provider')}
          title={`Card data via ${providerLabel(provider)}`}
        >
          <span className={dotClass('provider')} aria-hidden />
          {providerLabel(provider)}
        </span>
      )}
      {priceLang && (
        <span
          className={badgeClass('price')}
          title={t('fallback.priceFrom').replace('{lang}', priceLabel)}
        >
          <span className={dotClass('price')} aria-hidden />
          {t('fallback.price')} {priceLabel}
        </span>
      )}
      {imageLang && (
        <span
          className={badgeClass('image')}
          title={t('fallback.imageFrom').replace('{lang}', sourceLabel(imageLang))}
        >
          <span className={dotClass('image')} aria-hidden />
          {t('fallback.image')} {sourceLabel(imageLang)}
        </span>
      )}
      {hasCustomImage && (
        <span
          className={badgeClass('customImage')}
          title={t('fallback.customImageDesc')}
        >
          <span className={dotClass('customImage')} aria-hidden />
          🖼 {t('fallback.customImage')}
        </span>
      )}
    </div>
  )
}
