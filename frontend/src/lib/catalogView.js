export function sortOffers(offers,mode='price') {
 const number=v=>typeof v==='number'&&Number.isFinite(v)?v:Infinity
 const stamp=v=>Number.isFinite(Date.parse(v))?Date.parse(v):-Infinity
 return [...offers].sort((a,b)=>(mode==='expensive'?number(b.total_known_cost_rub??b.price_rub)-number(a.total_known_cost_rub??a.price_rub):mode==='newest'?stamp(b.observed_at)-stamp(a.observed_at):mode==='name'?a.name.localeCompare(b.name,'ru'):number(a.total_known_cost_rub??a.price_rub)-number(b.total_known_cost_rub??b.price_rub))||(a.id||0)-(b.id||0))
}
export function priceOriginLabel(origin,verifiedAt){return origin==='reference'?'Справочная цена':origin==='seller_declared'?'Заявлено продавцом':origin==='catalog_import'?'Цена по прайс-листу':verifiedAt?'Цена сверена по карточке':'Цена не подтверждена'}

export function catalogQuery(q, category, page = 1) {
 return new URLSearchParams({q,...(category?{category}:{}),page:String(page),page_size:'24'}).toString()
}

const clean = value => typeof value === 'string' ? value.trim().toLocaleLowerCase('ru-RU').replace(/\s+/g, ' ') : ''

function packageType(name) {
 const title = clean(name)
 if (/\bbox\b/.test(title)) return 'box'
 if (/\b(?:oem|tray)\b/.test(title)) return 'oem'
 if (/\bbulk\b/.test(title)) return 'bulk'
 if (/\b(?:retail|rtl)\b/.test(title)) return 'retail'
 return ''
}

export function groupExactOffers(rows) {
 const groups = new Map()
 for (const offer of rows) {
   const product = offer.attributes?.catalog_product
   const brand = clean(product?.brand)
   const code = clean(product?.vendor_code)
   // A general hardware ID describes a chip, not one retail SKU or package.
   const key = offer.origin === 'catalog_import' && brand && code
     ? JSON.stringify([offer.category, offer.condition, brand, code, packageType(offer.name)])
     : offer
   const group = groups.get(key) || []
   if (!groups.has(key)) groups.set(key, group)
   group.push(offer)
 }
 return [...groups.values()]
}
