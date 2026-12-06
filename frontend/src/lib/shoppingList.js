import { money } from './savedPrices.js'

export const partPriceKnown = price => Number.isSafeInteger(price) && price >= 0
export const partQuantity = part => part.category === 'Оперативная память' && Number.isInteger(part.quantity) && part.quantity >= 1 && part.quantity <= 16 ? part.quantity : 1

export function productUrl(value) {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : ''
  } catch {
    return ''
  }
}

export function offerLink(value) {
  if (typeof value !== 'string') return ''
  if (/^\/\?tab=marketplace&listing=[1-9]\d*$/.test(value)) return value
  return productUrl(value)
}

function purchaseSource(value) {
  const link = productUrl(value)
  if (!link) return 'Без ссылки'
  const url = new URL(link)
  const host = url.hostname.replace(/^www\./, '')
  if (host === 'e2e4online.ru' || host.endsWith('.e2e4online.ru')) return 'e2e4'
  if (host === 'regard.ru') return 'Регард'
  if (url.origin === globalThis.location?.origin && url.searchParams.get('tab') === 'marketplace') return 'Биржа UpgradeLab'
  return host
}

export function shoppingSummary(parts) {
  const groups = new Map()
  let total = 0
  let unknown = 0
  for (const part of parts) {
    const source = purchaseSource(part.url)
    if (!groups.has(source)) groups.set(source, [])
    groups.get(source).push(part)
    if (partPriceKnown(part.price)) total += part.price * partQuantity(part)
    else unknown++
  }
  return { groups: Array.from(groups, ([source, items]) => ({ source, items })), total, unknown }
}

export function shoppingText(parts) {
  const { groups, total, unknown } = shoppingSummary(parts)
  const lines = groups.flatMap(({source, items}) => ['', source, ...items.map(part =>
    `• ${part.category} — ${part.name}${partQuantity(part)>1 ? ` × ${partQuantity(part)}` : ''} · ${partPriceKnown(part.price) ? money(part.price * partQuantity(part)) : 'Цена не указана'}` +
    (productUrl(part.url) ? `\n  ${productUrl(part.url)}` : '')
  )])
  return ['Список покупок UpgradeLab', ...lines, '',
    `${unknown ? 'Известная часть суммы' : 'Сумма записанных цен'} — ${money(total)}`,
    'Перед покупкой проверьте цену, наличие и доставку.'].join('\n')
}
