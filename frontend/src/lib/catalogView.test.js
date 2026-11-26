import test from 'node:test'
import assert from 'node:assert/strict'
import { sortOffers,priceOriginLabel,catalogQuery,groupExactOffers } from './catalogView.js'
import { shoppingSummary, shoppingText, productUrl } from './shoppingList.js'
test('sorting is deterministic without mutating fetched offers',()=>{const rows=[{id:2,name:'B',price_rub:200},{id:1,name:'A',price_rub:100}];assert.deepEqual(sortOffers(rows).map(x=>x.id),[1,2]);assert.equal(rows[0].id,2);assert.deepEqual(sortOffers(rows,'name').map(x=>x.id),[1,2])})
test('unknown observation date cannot be newest',()=>{assert.equal(sortOffers([{id:1,name:'A',observed_at:null},{id:2,name:'B',observed_at:'2026-11-09T12:00:00Z'}],'newest')[0].id,2)})
test('catalogue or seller evidence never becomes verified badge',()=>{assert.match(priceOriginLabel('seller_declared','2026-11-09'),/продавцом/);assert.match(priceOriginLabel('catalog_import','2026-11-09'),/прайс/);assert.match(priceOriginLabel('public_page',null),/не подтверждена/)})

test('reference price cannot receive verified badge',()=>{assert.match(priceOriginLabel('reference','2026-11-10'),/Справочная/);assert.doesNotMatch(priceOriginLabel('reference','2026-11-10'),/сверена/)})

test('all categories sends no empty enum filter to the real catalog API',()=>{
 const all=new URLSearchParams(catalogQuery('Ryzen 5','',2))
 assert.equal(all.has('category'),false)
 assert.equal(all.get('q'),'Ryzen 5')
 assert.equal(all.get('page'),'2')
 assert.equal(new URLSearchParams(catalogQuery('','CPU')).get('category'),'CPU')
})

test('comparison separates packaging, condition and unproven retail variants',()=>{
 const base={ origin:'catalog_import',category:'CPU',condition:'new',name:'Ryzen 5 7600 OEM',
   attributes:{catalog_product:{brand:'AMD',vendor_code:'100-000001015'}} }
 const offers=[{...base,id:1},{...base,id:2},{...base,id:3,name:'Ryzen 5 7600 BOX'},
   {...base,id:4,condition:'used'},{...base,id:5,origin:'seller_declared'},
   {...base,id:6,attributes:{catalog_product:{brand:'AMD',sku:'100-000001015'}}}]
 assert.deepEqual(groupExactOffers(offers).map(items=>items.map(row=>row.id)),[[1,2],[3],[4],[5],[6]])
})

test('checklist groups official e2e4 links and does not count missing prices as zero',()=>{
 const parts=[
   {category:'Процессор',name:'Ryzen 5 7600',url:'https://novosibirsk.e2e4online.ru/item/1',price:13000},
   {category:'Кулер',name:'AG400',url:'https://e2e4online.ru/item/2',price:null},
   {category:'Корпус',name:'Уже есть',price:0},
 ]
 const summary=shoppingSummary(parts)
 assert.equal(summary.total,13000)
 assert.equal(summary.unknown,1)
 assert.deepEqual(summary.groups.map(group=>group.source),['e2e4','Без ссылки'])
 assert.match(shoppingText(parts), /AG400 · Цена не указана/)
 assert.match(shoppingText(parts), /Известная часть суммы/)
 assert.equal(productUrl('https://user:pass@example.org/product'),'')
})
