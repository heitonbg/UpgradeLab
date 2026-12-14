"""Unified query regressions; every external socket is forbidden."""
import sys,json,tempfile,unittest
from pathlib import Path
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from unittest.mock import patch
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
from sqlalchemy import create_engine,select,delete
from sqlalchemy.orm import Session
from app.db.models import Base,StoreOffer,Hardware,Listing,ListingOwner,User,ListingDelivery,SearchJob
from app.services.cities import BY_ID
from app.core import price_time
from app.schemas.offers import SearchOffers
from app.services.offers import search_offers,available_offers,search_key,collect_source
from app.services.offer_geography import offer_scope,geo_details
from app.services.technical_evidence import storage_status,psu_status
from app.services.builds import BuildRequest,assemble
from app.services.source_permissions import network_allowed
from app.services.result_access import current_result,listing_revision
from scripts.catalog_fixture import seed,rows,schema,rights,csv_bytes
from app.services.catalog_import import prepare_import,apply_import
from app.services.catalog_access import fixture_catalog
NOW=datetime(2026,11,9,12,5,tzinfo=timezone.utc)
KEM=next(k for k,v in BY_ID.items() if v['name']=='Кемерово')
MOS=next(k for k,v in BY_ID.items() if v['name']=='Москва')

def geography(city=KEM):return {'city_id':city,'location_kind':'store_stock','availability':'in_stock','checked_at':NOW.isoformat(),'basis':'Synthetic reviewed stock fixture'}
def technical():return {'storage_slots':{'applies_to':'ASRock B450M-HDV R4.0 DDR4','slots':[{'kind':'SATA','interfaces':['SATA'],'sizes':[],'available':2},{'kind':'M.2','interfaces':['NVMe'],'sizes':[2280],'available':1}], 'basis':'Synthetic reviewed board fixture','source_url':'fixture://reviewed-board'},
    'power_connectors':{'applies_to':'MSI MAG A650BN 650W','atx24':True,'eps_4plus4':1,'pcie_6plus2':2,'basis':'Synthetic connector fixture','source_url':'fixture://reviewed-psu'},'system_connector_requirements':{'pcie_6plus2':1,'gpu_model':'GeForce RTX 5060','gpu_vram':8,'basis':'Synthetic GPU requirements'}}

class UnifiedGeoTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
  self.engine=create_engine('sqlite:///'+(self.root/'test.fixture.db').as_posix());Base.metadata.create_all(self.engine)
  self.addCleanup(self.engine.dispose);self.db=Session(self.engine);self.addCleanup(self.db.close)
  seed(self.db);self.db.add(User(id=1,email='fixture@example.invalid',name='Fixture seller',password_hash='not-a-password'));self.db.commit()
  self.addCleanup(patch.stopall)
  patch('app.core.price_time.utc_now',return_value=NOW).start()
  self.socket=patch('socket.socket',side_effect=AssertionError('No external sockets')).start()
  patch('app.core.config.settings.source_permissions','{}').start()
 def listing(self,city=KEM,price='18000',title='GeForce RTX 5060 8GB',hardware_id=2,**changes):
  item=Listing(title=title,price=price,city_id=city,category='GPU',hardware_id=hardware_id,condition='Б/У',contact='fixture contact',description='',listing_type='sale',publication_status='active',created_at=NOW.replace(tzinfo=None),updated_at=NOW.replace(tzinfo=None),availability_confirmed_at=NOW.replace(tzinfo=None))
  for k,v in changes.items():setattr(item,k,v)
  self.db.add(item);self.db.flush();self.db.add(ListingOwner(listing_id=item.id,user_id=1));self.db.commit();return item
 def find(self,**kw):return search_offers(self.db,SearchOffers(query='RTX 5060',category='GPU',sources=['upgradelab'],**kw))
 def test_early_model_filter_matches_previous_pipeline(self):
  from app.services.offers import _matching_search_rows
  self.listing()
  self.listing(MOS, title='GeForce RTX 5060 8GB')
  for source, url, title in [
      ('regard', 'https://www.regard.ru/product/1101/gpu', 'GeForce RTX 5060 8GB'),
      ('e2e4', 'https://moscow.e2e4online.ru/catalog/item/1102/', 'GeForce RTX 4060 8GB'),
  ]:
   self.db.add(StoreOffer(source=source, url=url, name=title, category='GPU',
       price_rub=30000, condition='new', observed_at=NOW.replace(tzinfo=None),
       origin='public_page', attributes=json.dumps({'geography':geography()})))
  self.db.commit()

  def previous(*args, search_payload=None, **kwargs):
   result = available_offers(*args, **kwargs)
   return _matching_search_rows(result, search_payload) if search_payload is not None else result

  for query, scope, offset in [('rtx5060', {}, 0), ('RTX', {'city_id':KEM,'geo_mode':'local'}, 1),
                               ('RTX 5060 Ti', {}, 0), ('RTX 5060 16GB', {}, 0), ('RTX', {}, 50)]:
   with self.subTest(query=query, scope=scope, offset=offset):
    def payload():
     return SearchOffers(query=query, category='GPU', catalog_only=True, offset=offset, limit=1,
                         sources=['regard','e2e4','upgradelab'], **scope)
    current = search_offers(self.db, payload())
    with patch('app.services.offers.available_offers', side_effect=previous):
     baseline = search_offers(self.db, payload())
    self.assertEqual(current, baseline)

 def test_single_source_search_keeps_cross_store_safety_and_syncs_once(self):
  self.listing(price='6000')
  for source, url in [('regard', 'https://www.regard.ru/product/1001/gpu'),
                      ('e2e4', 'https://moscow.e2e4online.ru/catalog/item/1002/')]:
   self.db.add(StoreOffer(source=source, url=url, name='GeForce RTX 5060 8GB',
       category='GPU', hardware_id=2, price_rub=40000, condition='new',
       observed_at=NOW.replace(tzinfo=None), origin='public_page', attributes='{}'))
  self.db.commit()
  from app.services.internal_offers import sync_internal
  with patch('app.services.internal_offers.sync_internal', wraps=sync_internal) as sync:
   self.assertEqual(self.find()['offers'], [])
   sync.assert_called_once_with(self.db, browse=True)
  self.db.execute(delete(StoreOffer).where(StoreOffer.source=='e2e4'))
  self.db.commit()
  self.assertEqual(len(self.find()['offers']), 1)

 def test_empty_category_lookup_uses_local_listings_and_keeps_geo(self):
  self.listing()
  self.listing(MOS)
  request=SearchOffers(query='   ',category='GPU',sources=['upgradelab'],city_id=KEM,geo_mode='local')
  result=search_offers(self.db,request)
  self.assertEqual(len(result['offers']),1)
  self.socket.assert_not_called()

 def test_empty_query_never_starts_external_search(self):
  from pydantic import ValidationError
  for sources, method in ((['dns'],'http'),(['regard'],'web'),(['upgradelab','dns'],'http')):
   with self.subTest(sources=sources,method=method), self.assertRaises(ValidationError):
    SearchOffers(query='',category='GPU',sources=sources,method=method)

 def test_public_search_accepts_series_and_hyphenated_model(self):
  self.listing()
  for query in ('rtx','RTX-5060','rtx5060'):
   with self.subTest(query=query):
    result=search_offers(self.db,SearchOffers(query=query,category='GPU',sources=['upgradelab']))
    self.assertEqual(len(result['offers']),1)

 def test_both_sources_answer_when_only_marketplace_matches(self):
  self.listing()
  with patch('app.services.source_permissions.network_allowed', return_value=True), patch('app.services.offers.search_public',side_effect=AssertionError('local lookup only')):
   result=search_offers(self.db,SearchOffers(query='RTX 5060',category='GPU',sources=['regard','upgradelab']))
  summaries={s['source']:s for s in result['sources']}
  self.assertEqual(summaries['regard']['catalog_result'],'catalog_empty')
  self.assertEqual(summaries['upgradelab']['matched_count'],1)
  self.socket.assert_not_called()

 def test_local_and_other_city(self):
  self.listing();self.listing(MOS)
  self.assertEqual(len(self.find(city_id=KEM,geo_mode='local')['offers']),1)
  self.assertEqual(len(self.find()['offers']),2)
 def test_empty_regard_catalog_has_distinct_reason(self):
  result=search_offers(self.db,SearchOffers(query='RTX',category='GPU',sources=['regard']))
  self.assertEqual(result['diagnostics']['reason'],'catalog_empty')
  self.assertEqual(result['offers'],[])

 def test_empty_result_distinguishes_filters_from_no_match(self):
  self.listing()
  filtered=self.find(city_id=MOS,geo_mode='local')
  self.assertEqual(filtered['diagnostics']['reason'],'filtered')
  self.assertEqual(filtered['diagnostics']['excluded_by_filters'],1)
  missing=search_offers(self.db,SearchOffers(query='RTX 3090',category='GPU',sources=['upgradelab']))
  self.assertEqual(missing['diagnostics']['reason'],'no_matches')

 def test_unknown_city_is_all_only(self):
  self.listing(None)
  self.assertEqual(self.find()['offers'][0]['geography']['location_status'],'location_unknown')
  self.assertEqual(self.find(city_id=KEM,geo_mode='local')['offers'],[])
 def test_sold_withdrawn_and_broken_excluded(self):
  for status in ('sold','withdrawn'):self.listing(publication_status=status)
  self.listing(condition='Неисправное')
  self.assertEqual(self.find()['offers'],[])
 def test_old_active_listing_is_browsable_but_cannot_be_selected(self):
  old=NOW.replace(tzinfo=None)-timedelta(days=2)
  self.listing(hardware_id=None, updated_at=old, created_at=old, availability_confirmed_at=None)
  result=search_offers(self.db,SearchOffers(query='RTX',category='GPU',sources=['upgradelab']))
  self.assertEqual(len(result['offers']),1)
  self.assertFalse(result['offers'][0]['optimizer_eligible'])

 def test_deleted_listing_disappears_and_cached_id_cannot_reveal_it(self):
  item=self.listing();r=self.find()['offers'][0];self.db.execute(delete(ListingOwner).where(ListingOwner.listing_id==item.id));self.db.delete(item);self.db.commit()
  self.assertEqual(self.find()['offers'],[]);self.assertFalse(current_result(self.db,{'offer_id':r['id']}))
 def test_price_city_and_model_changes_are_live_even_with_search_cache(self):
  item=self.listing();initial=self.find(city_id=KEM,geo_mode='local');revision=listing_revision(self.db)
  item.price='19000';self.db.commit();self.assertEqual(self.find(city_id=KEM,geo_mode='local')['offers'][0]['price_rub'],19000)
  self.assertNotEqual(revision,listing_revision(self.db));item.city_id=MOS;self.db.commit()
  self.assertEqual(self.find(city_id=KEM,geo_mode='local')['offers'],[])
  item.title='GeForce RTX 5060 Ti 16GB';self.db.commit();self.assertEqual(self.find()['offers'],[])
 def test_ambiguous_and_wrong_vram_cannot_borrow_hardware(self):
  self.listing(title='GeForce RTX 5060 Ti',hardware_id=3)
  self.listing(title='GeForce RTX 5060 Ti 16GB',hardware_id=3)
  self.listing(title='GeForce RTX 5060 8GB / RTX 5060 Ti',hardware_id=2)
  self.assertEqual(self.find()['offers'],[])
 def test_vram_variants_are_separate(self):
  self.listing(title='GeForce RTX 5060 Ti 8GB',hardware_id=3);self.listing(title='GeForce RTX 5060 Ti 16GB',hardware_id=4)
  r=search_offers(self.db,SearchOffers(query='RTX 5060 Ti 16GB',category='GPU',sources=['upgradelab']))
  self.assertEqual(len(r['offers']),1);self.assertEqual(r['offers'][0]['hardware_id'],4)
 def test_ownership_required(self):
  item=self.listing();self.db.execute(delete(ListingOwner));self.db.commit();self.assertEqual(self.find()['offers'],[])
 def test_seller_price_is_not_verified(self):
  self.listing();r=self.find()['offers'][0]
  self.assertEqual(r['price_trust'],'seller_declared');self.assertIsNone(r['price_verified_at']);self.assertEqual(r['seller_type'],'private')
  self.socket.assert_not_called()
 def test_local_requires_city(self):
  with self.assertRaises(ValueError):SearchOffers(query='RTX 5060',category='GPU',geo_mode='local')
 def test_city_keys_and_limits_are_distinct(self):
  base=SearchOffers(query='RTX 5060',category='GPU')
  keys={search_key(base.model_copy(update=changes)) for changes in ({},{'city_id':KEM},{'city_id':MOS},{'geo_mode':'local','city_id':KEM},{'max_price':19000},{'limit':1})}
  self.assertEqual(len(keys),6)
  self.listing(price='18000');self.listing(price='19000')
  self.assertEqual(len(self.find(max_price=18500,limit=1)['offers']),1)
 def test_delivery_must_have_target_and_fresh_evidence(self):
  item=self.listing(MOS)
  self.assertEqual(self.find(city_id=KEM,geo_mode='delivery')['offers'],[])
  self.db.add(ListingDelivery(listing_id=item.id,evidence=json.dumps({'city_ids':[KEM],'cost_rub':None,'checked_at':NOW.isoformat(),'kind':'seller_declared','basis':'Fixture seller delivery statement'})));self.db.commit()
  r=self.find(city_id=KEM,geo_mode='delivery')['offers'][0]
  self.assertIsNone(r['geography']['delivery_cost_rub']);self.assertTrue(r['geography']['delivery_cost_unknown'])
 def test_known_delivery_cost_is_used_for_ranking_and_budget(self):
  item=self.listing(MOS)
  self.db.add(ListingDelivery(listing_id=item.id,evidence=json.dumps({'city_ids':[KEM],'cost_rub':1500,'checked_at':NOW.isoformat(),'kind':'seller_declared','basis':'Fixture seller delivery statement'})));self.db.commit()
  r=self.find(city_id=KEM,geo_mode='delivery')['offers'][0]
  self.assertEqual(r['price_rub'],18000);self.assertEqual(r['total_known_cost_rub'],19500)
 def test_network_sources_default_deny_including_avito(self):
  with patch('app.services.offers.search_public') as fetch:
   for source in ('dns','regard','avito'):
    r=collect_source(source,SearchOffers(query='RTX 5060',category='GPU',sources=[source]),None,{}, {})
    self.assertEqual(r[4]['outcome'],'access_not_permitted')
   fetch.assert_not_called()
 def test_import_is_private_and_direct_id_stays_hidden(self):
  self.import_fixture()
  self.assertEqual(search_offers(self.db,SearchOffers(query='RTX 5060',category='GPU',sources=['regard']))['offers'],[])
  row=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='GPU'))
  self.assertFalse(current_result(self.db,{'offer_id':row.id}))
 def import_fixture(self, city=KEM, products=None):
  config=schema();config['geography']=geography(city);config['technical']=technical()
  f=self.root/'fixture.csv';f.write_bytes(csv_bytes(rows(NOW.isoformat()) if products is None else products))
  s=self.root/'schema.json';s.write_text(json.dumps(config),encoding='utf-8')
  permission=rights();permission['confirmed_at']=NOW.isoformat()
  apply_import(self.engine,f,s,prepare_import(self.engine,f,s),permission,fixture=True)
 def test_50000_local_plan_retains_gpu_slot_for_gaming(self):
  self.db.add(Hardware(id=6, type='GPU', name='GeForce GTX 750', raw_score=3200, normalized_score=10, vram=2))
  self.db.add(Hardware(id=7, type='CPU', name='AMD Ryzen 3 3200G', socket='AM4', raw_score=7100, normalized_score=15))
  self.db.commit()
  products = rows(NOW.isoformat())
  products[0][1:4] = ['AMD Ryzen 5 5600G', 'CPU', '11200']
  products[1][1:4] = ['GeForce GTX 750 2GB', 'GPU', '8680']
  products[3][1:4] = ['DDR4 2666MHz 2x8GB KIT', 'memory', '13000']
  for sku, title, category, price in (
      ('9', 'AMD Ryzen 3 3200G', 'CPU', '4940'),
      ('10', 'DDR4 3200MHz 2x8GB KIT', 'memory', '14000'),
  ):
   products.append([sku, title, category, price, 'RUB', 'yes', NOW.isoformat(),
                    f'https://www.regard.ru/product/9900000{sku}/fixture-not-a-real-offer'])
  self.import_fixture(MOS, products)
  request = BuildRequest(scenario='build', auto_parts=True, budget=50000, game='Red Dead Redemption 2',
      mode='1080p_high', socket='AM4', ram_type='DDR4', ram_capacity_gb=16,
      price_sources=['regard'], city_id=KEM, geo_mode='local',
      allow_store_fallback=False, allow_platform_change=False, catalog_only=True)
  with fixture_catalog():
   result = assemble(request, self.db)
   editing = assemble(request.model_copy(update={'task_description': 'DaVinci Resolve'}), self.db)
  self.assertEqual(result['status'], 'partial')
  self.assertFalse(result['integrated_graphics'])
  self.assertFalse(result['gaming_fallback'])
  self.assertEqual(result['parts'], [])
  gaps = {part['type']: part for part in result['missing_parts']}
  self.assertEqual(len(gaps), 8)
  self.assertIn('GPU', gaps)
  self.assertIn('memory', gaps)
  self.assertIn('CPU', gaps)
  self.assertLessEqual(result['budget_plan']['reserved_for_missing'], 50000)
  self.assertFalse(editing.get('integrated_graphics'))
  self.socket.assert_not_called()

 def test_mixed_eight_part_build_is_draft_and_within_80000(self):
  self.import_fixture();self.listing()
  request=BuildRequest(scenario='build',auto_parts=True,budget=80000,game='Red Dead Redemption 2',mode='1080p_high',socket='AM4',ram_type='DDR4',ram_capacity_gb=16,price_sources=['upgradelab','regard'],city_id=KEM,geo_mode='local',allow_store_fallback=False,allow_platform_change=False)
  with fixture_catalog():r=assemble(request,self.db)
  self.assertEqual(len(r['parts']),8);self.assertLessEqual(r['total_price'],80000);self.assertEqual(r['status'],'draft');self.assertFalse(r['purchase_ready'])
  self.assertIn('seller_declared',[p['price_origin'] for p in r['parts']]);self.assertEqual(sum(p['price'] for p in r['parts']),r['total_price'])
  self.socket.assert_not_called()
 def test_local_build_keeps_local_parts_and_uses_only_delivery_prices_as_references(self):
  self.listing()
  cpu = self.db.get(Hardware, 1)
  self.listing(MOS, price='4000', title=cpu.name, hardware_id=cpu.id, category='CPU')
  delivered = self.listing(MOS, price='6000', title=cpu.name, hardware_id=cpu.id, category='CPU')
  self.db.add(ListingDelivery(listing_id=delivered.id, evidence=json.dumps({
      'city_ids':[KEM], 'cost_rub':750, 'checked_at':NOW.isoformat(),
      'kind':'seller_declared', 'basis':'Fixture seller delivery statement'})))
  self.db.commit()
  request = BuildRequest(scenario='build', auto_parts=True, budget=90000,
      game='Red Dead Redemption 2', mode='1080p_high', socket='AM4', ram_type='DDR4',
      ram_capacity_gb=16, price_sources=['upgradelab'], city_id=KEM, geo_mode='local',
      allow_store_fallback=False, allow_platform_change=False, catalog_only=True)
  result = assemble(request, self.db)
  self.assertEqual(result['status'], 'partial')
  self.assertEqual({part['type'] for part in result['parts']}, {'GPU'})
  cpu_gap = next(gap for gap in result['missing_parts'] if gap['type'] == 'CPU')
  self.assertEqual(cpu_gap['query'], cpu.name)
  self.assertEqual(cpu_gap['blocking_reason'], 'no_local_offers')
  self.assertEqual(cpu_gap['delivery_reference_price_rub'], 6750)
  self.assertEqual(cpu_gap['planning_reserve_rub'], 6750)
  self.assertEqual(cpu_gap['links'], [])
  cheaper = assemble(request.model_copy(update={'budget': 20000}), self.db)
  self.assertEqual({part['type'] for part in cheaper['parts']}, {'GPU'})
  self.assertLessEqual(cheaper['budget_plan']['reserved_for_missing'], 2000)
  self.assertEqual(next(gap for gap in cheaper['missing_parts'] if gap['type'] == 'CPU')
                   ['delivery_reference_price_rub'], 6750)
  self.socket.assert_not_called()

 def test_m2_unknown_incompatible_and_confirmed_are_distinct(self):
  board=SimpleNamespace(name='Maxsun B450M',attributes='{}');drive=SimpleNamespace(name='Netac NV3000-Q 512GB',category='storage',condition='new',source='regard',url='fixture://ssd',attributes='{}')
  self.assertEqual(storage_status(board,drive)['status'],'unknown')
  board.name='ASRock B450M-HDV R4.0 DDR4';board.attributes=json.dumps({'storage_slots':technical()['storage_slots']});self.assertEqual(storage_status(board,drive)['status'],'compatible')
  data=technical()['storage_slots'];data['slots']=[{'kind':'M.2','interfaces':['SATA'],'sizes':[2242],'available':1}]
  board.attributes=json.dumps({'storage_slots':data});self.assertEqual(storage_status(board,drive)['status'],'incompatible')
 def test_no_free_storage_slot_is_incompatible(self):
  data=technical()['storage_slots'];data['slots'][1]['available']=0
  board=SimpleNamespace(name='ASRock B450M-HDV R4.0 DDR4',attributes=json.dumps({'storage_slots':data}));drive=SimpleNamespace(name='Netac NV3000-Q 512GB',category='storage',condition='new',source='regard',url='fixture://ssd',attributes='{}')
  self.assertEqual(storage_status(board,drive)['reason'],'no_free_storage_slot')
 def test_psu_revision_model_and_connectors_distinct(self):
  for name,reason in [('DeepCool PF550 550W','psu_model_unknown'),('DeepCool PK650D V2 650W','psu_revision_unknown'),('MSI MAG A650BN 650W','psu_connectors_unknown')]:
   row=SimpleNamespace(name=name,category='psu',condition='new',source='regard',attributes='{}')
   self.assertEqual(psu_status(row)['reason'],reason)
  row=SimpleNamespace(name='MSI MAG A650BN 650W',category='psu',condition='new',source='regard',attributes=json.dumps(technical()))
  self.assertEqual(psu_status(row)['status'],'compatible')

 def test_cached_job_drops_changed_or_closed_offers(self):
  from app.services.search_jobs import public_job
  item=self.listing();offer=self.find()['offers'][0]
  job=SimpleNamespace(id='a'*48,kind='assemble',status='completed',progress='done',created_at=NOW.replace(tzinfo=None),updated_at=NOW.replace(tzinfo=None),error=None,result=json.dumps({'parts':[{'offer_id':offer['id'],'price':18000}]}))
  self.assertIsNotNone(public_job(job,self.db)['result'])
  item.city_id=MOS;self.db.commit();self.assertIsNone(public_job(job,self.db)['result'])
 def test_job_keys_include_city_and_listing_revision(self):
  from app.services.search_jobs import create_job
  item=self.listing();payload={'city_id':KEM,'geo_mode':'local'}
  with patch('app.services.search_jobs.executor.submit'):
   first=create_job(self.db,'assemble',payload,'fixture-request-0001')
   same=create_job(self.db,'assemble',payload,'fixture-request-0001');self.assertEqual(first['id'],same['id'])
   other=create_job(self.db,'assemble',{'city_id':MOS,'geo_mode':'local'},'fixture-request-0001');self.assertNotEqual(first['id'],other['id'])
   item.price='19000';self.db.commit();changed=create_job(self.db,'assemble',payload,'fixture-request-0001')
   self.assertNotEqual(first['id'],changed['id'])
 def test_delivery_declaration_requires_listing_owner(self):
  from app.api.listings import declare_delivery,SellerDeliveryRequest
  from fastapi import HTTPException
  item=self.listing()
  with self.assertRaises(HTTPException):declare_delivery(item.id,SellerDeliveryRequest(city_ids=[MOS],cost_rub=None),self.db,SimpleNamespace(id=2))
  evidence=declare_delivery(item.id,SellerDeliveryRequest(city_ids=[MOS],cost_rub=None),self.db,SimpleNamespace(id=1))
  self.assertEqual(evidence['kind'],'seller_declared');self.assertIsNone(evidence['cost_rub'])
 def test_new_table_migrates_without_rewriting_legacy_records(self):
  from sqlalchemy import inspect
  target=create_engine('sqlite://')
  try:
   Base.metadata.create_all(target,tables=[t for t in Base.metadata.sorted_tables if t.name!='listing_delivery'])
   with Session(target) as old:
    old.add(User(id=17,email='legacy@example.invalid',name='Legacy',password_hash='legacy snapshot'));old.commit()
   self.assertNotIn('listing_delivery',inspect(target).get_table_names())
   ListingDelivery.__table__.create(target,checkfirst=True)
   with Session(target) as migrated:self.assertEqual(migrated.get(User,17).password_hash,'legacy snapshot')
   self.assertIn('listing_delivery',inspect(target).get_table_names())
  finally:target.dispose()
 def test_upgrade_uses_own_offer_in_the_selected_city(self):
  from app.api.calculate import post_calculate
  from app.schemas.calculate import CalculateRequest
  self.listing();self.db.add(Hardware(id=10,type='GPU',name='GeForce GTX 1650',vram=4,raw_score=8000,normalized_score=20));self.db.commit()
  payload=CalculateRequest(cpu_id=1,gpu_id=10,ram_manual={'type':'DDR4','capacity_gb':16,'channels':2},game='Red Dead Redemption 2',mode='1080p_high',budget=25000,price_sources=['upgradelab'],city_id=KEM,geo_mode='local')
  r=post_calculate(payload,self.db)
  self.assertEqual(r.upgrade_id,2);self.assertEqual(r.avg_price,18000)
  self.assertEqual(r.upgrade_price['price_origin'],'seller_declared');self.assertIsNone(r.upgrade_price['price_verified_at'])
  other=post_calculate(payload.model_copy(update={'city_id':MOS}),self.db)
  self.assertFalse(other.upgrade_price and other.upgrade_price.get('avg_price'))
 def test_known_local_prices_complete_but_unknown_connectors_draft(self):
  self.import_fixture()
  with fixture_catalog():
   for row in self.db.scalars(select(StoreOffer)):
    attrs=json.loads(row.attributes);attrs['price_verification']={'status':'verified','checked_at':NOW.isoformat()}
    dimensions={'motherboard':{'form_factor':'mATX'},
        'GPU':{'length_mm':250,'height_mm':115,'thickness_mm':40},
        'case':{'board_formats':['mATX'],'psu_formats':['ATX'],'max_gpu_length_mm':400,'max_cooler_height_mm':200,
                'gpu_height_clearance_mm':160,'gpu_thickness_clearance_mm':65},
        'psu':{'form_factor':'ATX'},'cooler':{'height_mm':150}}
    attrs.update(dimensions.get(row.category,{}));row.attributes=json.dumps(attrs);row.origin='product_page'
   self.db.commit()
   request=BuildRequest(scenario='build',auto_parts=True,budget=80000,game='Red Dead Redemption 2',mode='1080p_high',socket='AM4',ram_type='DDR4',ram_capacity_gb=16,price_sources=['regard'],city_id=KEM,geo_mode='local',allow_store_fallback=False,allow_platform_change=False)
   r=assemble(request,self.db);self.assertEqual(r['status'],'complete');self.assertTrue(r['purchase_ready'])
   gpu=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='GPU'))
   original=gpu.attributes
   attrs=json.loads(original);attrs.pop('height_mm');gpu.attributes=json.dumps(attrs);self.db.commit()
   r=assemble(request,self.db);self.assertEqual(r['status'],'draft');self.assertFalse(r['purchase_ready'])
   self.assertIn('case_gpu_height',r['physical_compatibility']['missing'])
   gpu.attributes=original
   supply=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='psu'));attrs=json.loads(supply.attributes);attrs.pop('power_connectors');supply.attributes=json.dumps(attrs);self.db.commit()
   r=assemble(request,self.db);self.assertEqual(r['status'],'draft');self.assertFalse(r['purchase_ready']);self.assertEqual(r['compatibility_status'],'unknown')
 def test_psu_power_and_connector_incompatibility_are_explicit(self):
  row=SimpleNamespace(name='MSI MAG A650BN 650W',category='psu',condition='new',source='regard',attributes=json.dumps(technical()))
  cpu=SimpleNamespace(name='AMD Ryzen 5 5600');gpu=SimpleNamespace(name='GeForce RTX 4090')
  self.assertEqual(psu_status(row,cpu,gpu)['reason'],'psu_insufficient_power')
  data=technical();data['power_connectors']['atx24']=False;row.attributes=json.dumps(data)
  self.assertEqual(psu_status(row)['reason'],'psu_connectors_insufficient')
 def test_stale_store_stock_is_not_local_and_unavailable_is_excluded(self):
  row=StoreOffer(source='oldi',url='https://www.oldi.ru/catalog/element/990111/',name='GeForce RTX 5060 8GB',category='GPU',price_rub=19000,hardware_id=2,observed_at=NOW.replace(tzinfo=None),origin='public_page',condition='new',attributes=json.dumps({'geography':{**geography(),'checked_at':(NOW-timedelta(days=2)).isoformat()}}))
  self.db.add(row);self.db.commit()
  p=SearchOffers(query='RTX 5060',category='GPU',sources=['oldi'],city_id=KEM,geo_mode='local')
  self.assertEqual(search_offers(self.db,p)['offers'],[])
  row.attributes=json.dumps({'geography':{**geography(),'availability':'unavailable'}});self.db.commit()
  self.assertEqual(search_offers(self.db,p.model_copy(update={'geo_mode':'all'}))['offers'],[])

 def test_technical_configuration_cannot_inject_price_verification(self):
  from app.schemas.catalog import CatalogSchema
  config=schema();config['technical']={'price_verification':{'status':'verified','checked_at':NOW.isoformat()}}
  with self.assertRaises(ValueError):CatalogSchema.model_validate(config)
 def test_delivery_changes_invalidate_cached_snapshot(self):
  item=self.listing(MOS)
  delivery={'city_ids':[KEM],'cost_rub':1500,'checked_at':NOW.isoformat(),'kind':'seller_declared','basis':'Fixture delivery statement'}
  row=ListingDelivery(listing_id=item.id,evidence=json.dumps(delivery));self.db.add(row);self.db.commit()
  result=self.find(city_id=KEM,geo_mode='delivery')['offers'][0]
  snapshot={'offer_id':result['id'],'goods_price_rub':18000,'geography':result['geography']}
  self.assertTrue(current_result(self.db,snapshot))
  delivery['cost_rub']=2500;row.evidence=json.dumps(delivery);self.db.commit()
  self.assertFalse(current_result(self.db,snapshot))
  self.find(city_id=KEM,geo_mode='delivery');self.assertFalse(current_result(self.db,snapshot))

 def test_combined_cpu_gpu_title_cannot_borrow_single_hardware_id(self):
  self.listing(title='GeForce RTX 5060 8GB + Ryzen 5 5600',hardware_id=2)
  self.assertEqual(self.find()['offers'],[])

 def test_new_internal_offer_has_durable_id_even_on_search_cache_hit(self):
  self.listing();self.find()
  second=self.listing(price='19500');r=self.find()
  self.assertTrue(r['search_cached'])
  offer=next(o for o in r['offers'] if o['price_rub']==19500)
  with Session(self.engine) as reader:self.assertIsNotNone(reader.get(StoreOffer,offer['id']))

 def test_saved_local_price_does_not_stay_confirmed_after_location_change(self):
  from app.services.saved_prices import capture_snapshot,review_prices
  row=StoreOffer(source='oldi',url='https://www.oldi.ru/catalog/element/990222/',name='GeForce RTX 5060 8GB',category='GPU',price_rub=19000,hardware_id=2,observed_at=NOW.replace(tzinfo=None),origin='product_page',condition='new',attributes=json.dumps({'geography':geography(),'price_verification':{'status':'verified','checked_at':NOW.isoformat()}}))
  self.db.add(row);self.db.commit()
  payload=SearchOffers(query='RTX 5060',category='GPU',city_id=KEM,geo_mode='local')
  with offer_scope(payload):g=geo_details(row)
  result={'total_price':19000,'parts':[{'type':'GPU','name':row.name,'price':19000,'offer_id':row.id,'price_url':row.url,'geography':g,'delivery_cost_rub':0}]}
  data={'result':result,'price_snapshot':capture_snapshot(self.db,result)}
  self.assertEqual(review_prices(self.db,data)['current_total'],19000)
  attrs=json.loads(row.attributes);attrs['geography']=geography(MOS);row.attributes=json.dumps(attrs);self.db.commit()
  self.assertIsNone(review_prices(self.db,data)['current_total']);self.assertEqual(review_prices(self.db,data)['historical_total'],19000)

 def test_regard_delivery_is_discoverable_but_cost_and_availability_stay_unknown(self):
  from app.services.offer_geography import filter_geography
  from app.schemas.geography import GeoQuery
  row=StoreOffer(source='regard',url='https://www.regard.ru/catalog/1010/example',name='DDR4 memory',category='RAM',price_rub=15990,hardware_id=None,observed_at=NOW.replace(tzinfo=None),origin='catalog_import',condition='new',attributes='{}')
  payload=GeoQuery(city_id=KEM,geo_mode='delivery')
  details=geo_details(row,payload)
  self.assertTrue(details['delivery_match'])
  self.assertEqual(details['delivery_status'],'store_delivery_cost_unconfirmed')
  self.assertIsNone(details['delivery_cost_rub'])
  self.assertTrue(details['delivery_cost_unknown'])
  self.assertEqual(filter_geography([row],payload),[row])
  other=StoreOffer(source='oldi',url='https://www.oldi.ru/example',name='DDR4 memory',category='RAM',price_rub=15990,hardware_id=None,observed_at=NOW.replace(tzinfo=None),origin='public_page',condition='new',attributes='{}')
  self.assertFalse(geo_details(other,payload)['delivery_match'])
