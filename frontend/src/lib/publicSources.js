export const PUBLIC_SOURCES=Object.freeze([
 ['regard','Регард'],['upgradelab','Биржа UpgradeLab'],['e2e4','e2e4'],
 ['compday','CompDay'],['xcom','X‑Com'],['kns','KNS'],
])
export function publicSourceIds(value) {
 const allowed=PUBLIC_SOURCES.map(([id])=>id)
 return value==null?[...allowed]:[...new Set(value.filter(id=>allowed.includes(id)))]
}
