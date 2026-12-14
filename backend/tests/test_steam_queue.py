import asyncio,json,tempfile,time,unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine,select,func,update
from sqlalchemy.orm import Session
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.db.base import Base
from app.db.models import Hardware,SteamRequirements,SteamEnrichmentTask as Task,SteamSourceState
from app.services.steam_storage import request_requirements,read_status,local_game,claim,finish_task,fail_task,reserve_request,ensure_schema,with_requirements,enriched_profile
from app.services.steam_http import SteamFailure
from app.services.game_catalog import search_games
from app.services.adaptive_fps import predict_adaptive_fps
from app.workers.steam_requirements_worker import Worker
from test_steam_http_parser import fixture,catalog_rows

GAME='Clair Obscur: Expedition 33'
NOW=datetime(2026,11,16,5,0)
class SteamFixture(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'steam.db';self.engine=create_engine('sqlite:///'+self.path.as_posix(),connect_args={'check_same_thread':False,'timeout':20})
        self.addCleanup(self.engine.dispose);Base.metadata.create_all(self.engine)
        cpus,gpus=catalog_rows()
        with Session(self.engine) as db:
            for h in [*cpus,*gpus]:db.add(Hardware(id=h.id,type=h.type,name=h.name,raw_score=h.raw_score,normalized_score=h.raw_score,socket='AM4' if h.type=='CPU' else None))
            db.commit()
        self.gid=str(local_game(GAME)['id'])
        with Session(self.engine) as db:read_status(db,GAME)
    def enqueue(self,game=GAME,now=None):
        with Session(self.engine) as db:return request_requirements(db,game,now=now)
class SteamQueueTests(SteamFixture):
    def test_existing_cache_recovers_memory_and_quoted_preset_without_download(self):
        self.enqueue()
        data = fixture()
        data['pc_requirements']['recommended'] = (
            '<b>Memory:</b> 16 GB RAM <b>Additional Notes:</b> "Balanced" preset: 1080p/60 fps.')
        finish_task(self.engine, claim(self.engine, 'test'), 'test', data, 1903340)
        with Session(self.engine) as db:
            row = db.get(SteamRequirements, self.gid)
            parsed = json.loads(row.parsed_json)
            parsed['parser_version'] = row.parser_version = 'steam_requirements_v1'
            parsed['recommended'].pop('ram_gb')
            parsed['recommended']['target_preset'] = None
            parsed['official_target']['preset'] = None
            row.parsed_json = json.dumps(parsed)
            db.commit()
            state = read_status(db, GAME)
            self.assertEqual(state['requirements']['recommended']['ram_gb'], 16)
            self.assertEqual(state['requirements']['official_target']['preset'], 'balanced')
            self.assertFalse(state['refresh_pending'])

    def test_minimum_only_refresh_cannot_replace_resolved_recommended(self):
        for days, level in [(0, 'recommended'), (31, 'minimum')]:
            now = NOW + timedelta(days=days)
            self.enqueue(now=now)
            data = fixture()
            data['pc_requirements'] = {level: data['pc_requirements']['recommended']}
            finish_task(self.engine, claim(self.engine, 'test', now), 'test', data, 1903340, now)
        with Session(self.engine) as db:
            self.assertTrue(read_status(db, GAME)['requirements']['recommended']['fully_resolved'])

    def test_revision_clears_requirements_once_and_preserves_hardware(self):
        from app.services.steam_storage import reset_requirements_cache_once

        def fill():
            self.enqueue()
            task = claim(self.engine, 'owner')
            finish_task(self.engine, task, 'owner', fixture(), 1903340)

        fill()
        self.assertTrue(reset_requirements_cache_once(self.engine, 'test-v1'))
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(SteamRequirements)), 0)
            self.assertEqual(db.scalar(select(func.count()).select_from(Task)), 0)
            self.assertGreater(db.scalar(select(func.count()).select_from(Hardware)), 0)
        fill()
        self.assertFalse(reset_requirements_cache_once(self.engine, 'test-v1'))
        with Session(self.engine) as db:
            self.assertEqual(read_status(db, GAME)['status'], 'available')

    def test_search_waits_for_cached_recommended_pair(self):
        from sqlalchemy.orm import sessionmaker
        from app.services.steam_storage import wait_for_search_requirements

        def worker_finishes(_delay):
            task = claim(self.engine, 'owner')
            finish_task(self.engine, task, 'owner', fixture(), 1903340)

        messages = []
        with patch('app.core.config.settings.steam_worker_enabled', True), patch('time.sleep', side_effect=worker_finishes):
            result = wait_for_search_requirements(sessionmaker(self.engine), GAME, messages.append)
        self.assertTrue(result['requirements']['recommended']['fully_resolved'])
        self.assertEqual(len(messages), 1)

    def test_worker_index_covers_every_selectable_game(self):
        from app.services.game_catalog import catalog
        from app.services.steam_storage import _local_index
        ids = {str(game['id']) for game in catalog() if game['selectable']}
        self.assertFalse(ids.difference(_local_index()[0]))

    def test_catalog_batch_reserves_room_and_prioritizes_user(self):
        from app.services.steam_storage import queue_catalog_batch
        with patch('app.core.config.settings.steam_max_pending', 3):
            count = queue_catalog_batch(self.engine, ['Portal 2', 'CS2', self.gid], NOW)
            self.assertEqual(count, 2)
            self.assertEqual(queue_catalog_batch(self.engine, ['Portal 2', 'CS2'], NOW), 0)
            self.enqueue(now=NOW)
            self.assertEqual(claim(self.engine, 'worker', NOW)['game_id'], self.gid)

    def test_background_respects_negative_cache_and_claims_after_expiry(self):
        from app.services.steam_storage import queue_catalog_batch
        gid = str(local_game('Portal 2')['id'])
        self.assertEqual(queue_catalog_batch(self.engine, [gid], NOW), 1)
        task = claim(self.engine, 'worker', NOW)
        finish_task(self.engine, task, 'worker', fixture(620), 620, NOW)
        self.assertEqual(queue_catalog_batch(self.engine, [gid], NOW + timedelta(days=1)), 0)
        self.assertEqual(queue_catalog_batch(self.engine, [gid], NOW + timedelta(days=31)), 1)
        self.assertEqual(claim(self.engine, 'again', NOW + timedelta(days=31))['id'], task['id'])

    def test_hundred_concurrent_selections_create_one_task(self):
        with ThreadPoolExecutor(max_workers=20) as pool:results=list(pool.map(lambda _:self.enqueue(),range(100)))
        with Session(self.engine) as db:self.assertEqual(db.scalar(select(func.count()).select_from(Task)),1)
        self.assertTrue(all(r['status']=='queued' for r in results))
    def test_two_games_create_two_tasks(self):
        self.enqueue();self.enqueue('Portal 2')
        with Session(self.engine) as db:self.assertEqual(db.scalar(select(func.count()).select_from(Task)),2)
    def test_lease_atomic_claim_and_restart(self):
        self.enqueue(now=NOW)
        with ThreadPoolExecutor(max_workers=2) as pool:rows=list(pool.map(lambda owner:claim(self.engine,owner,NOW),['a','b']))
        first=next(r for r in rows if r);self.assertEqual(sum(r is not None for r in rows),1)
        self.assertIsNone(claim(self.engine,'restart',NOW+timedelta(seconds=119)))
        later=claim(self.engine,'restart',NOW+timedelta(seconds=121));self.assertEqual(later['id'],first['id']);self.assertEqual(later['attempts'],2)
        self.assertIsNone(finish_task(self.engine,first,first['lease_owner'],fixture(),1903340,NOW+timedelta(seconds=122)))
    def test_exhausted_crashed_lease_is_terminal(self):
        self.enqueue(now=NOW)
        for i in range(3):self.assertIsNotNone(claim(self.engine,str(i),NOW+timedelta(seconds=i*121)))
        self.assertIsNone(claim(self.engine,'again',NOW+timedelta(seconds=400)))
        with Session(self.engine) as db:self.assertEqual(db.scalar(select(Task.status)),'failed')
    def test_failures_stop_after_bounded_attempts(self):
        self.enqueue(now=NOW)
        for i in range(3):
            now=NOW+timedelta(minutes=i*5);task=claim(self.engine,'owner',now);self.assertIsNotNone(task)
            fail_task(self.engine,task,'owner',SteamFailure('http_503',transient=True),now)
        self.assertIsNone(claim(self.engine,'owner',NOW+timedelta(hours=1)))
        with Session(self.engine) as db:self.assertEqual(db.scalar(select(Task.status)),'failed')
    def test_retry_after_and_source_cooldown_persist(self):
        self.enqueue(now=NOW);task=claim(self.engine,'owner',NOW)
        fail_task(self.engine,task,'owner',SteamFailure('http_429',retry_after=600,transient=True),NOW)
        self.assertEqual(reserve_request(self.engine,NOW+timedelta(seconds=1)),599)
        with Session(self.engine) as db:self.assertEqual(db.get(Task,task['id']).next_attempt_at,NOW+timedelta(seconds=600))
    def test_403_cools_source_for_day(self):
        self.enqueue(now=NOW);task=claim(self.engine,'owner',NOW)
        fail_task(self.engine,task,'owner',SteamFailure('http_403'),NOW)
        self.assertGreaterEqual(reserve_request(self.engine,NOW),86400)
    def test_request_spacing_is_persistent(self):
        self.assertEqual(reserve_request(self.engine,NOW),0)
        self.assertGreaterEqual(reserve_request(self.engine,NOW),3)
    def test_positive_cache_and_idempotent_refresh(self):
        self.enqueue(now=NOW);task=claim(self.engine,'owner',NOW);p=finish_task(self.engine,task,'owner',fixture(),1903340,NOW)
        again=self.enqueue(now=NOW+timedelta(days=1));self.assertEqual(again['status'],'available');self.assertFalse(again['refresh_pending'])
        self.assertIsNone(claim(self.engine,'owner',NOW+timedelta(days=1)))
        with Session(self.engine) as db:
            row=db.get(SteamRequirements,self.gid);version=row.content_sha256;row.expires_at=NOW;db.commit()
        self.enqueue(now=NOW+timedelta(days=31));task=claim(self.engine,'owner',NOW+timedelta(days=31));finish_task(self.engine,task,'owner',fixture(),1903340,NOW+timedelta(days=31))
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(SteamRequirements)),1);self.assertEqual(db.scalar(select(func.count()).select_from(Task)),1)
            self.assertEqual(db.get(SteamRequirements,self.gid).content_sha256,version)
    def test_missing_recommended_negative_cache(self):
        self.enqueue('Portal 2',NOW);task=claim(self.engine,'owner',NOW);finish_task(self.engine,task,'owner',fixture(620),620,NOW)
        result=self.enqueue('Portal 2',NOW+timedelta(days=1));self.assertEqual(result['status'],'no_recommended');self.assertFalse(result['refresh_pending'])
        self.assertIsNone(claim(self.engine,'owner',NOW+timedelta(days=1)))
    def test_empty_update_does_not_erase_old_data(self):
        self.enqueue(now=NOW);task=claim(self.engine,'owner',NOW);finish_task(self.engine,task,'owner',fixture(),1903340,NOW)
        with Session(self.engine) as db:row=db.get(SteamRequirements,self.gid);old=row.content_sha256;row.expires_at=NOW;db.commit()
        self.enqueue(now=NOW+timedelta(days=31));task=claim(self.engine,'owner',NOW+timedelta(days=31));empty={**fixture(),'pc_requirements':{}}
        finish_task(self.engine,task,'owner',empty,1903340,NOW+timedelta(days=31))
        with Session(self.engine) as db:self.assertEqual(db.get(SteamRequirements,self.gid).content_sha256,old)
    def test_disabled_worker_does_not_block_local_api(self):
        from app.api.steam_requirements import router
        from app.api.deps import get_db
        app=FastAPI();app.include_router(router)
        def db():
            with Session(self.engine) as session:yield session
        app.dependency_overrides[get_db]=db
        with TestClient(app) as c:
            start=time.perf_counter();r=c.post('/api/games/requirements',json={'game':GAME})
            self.assertEqual(r.status_code,200);self.assertEqual(r.json()['status'],'queued');self.assertLess(time.perf_counter()-start,1)
            self.assertEqual(c.get('/api/games/requirements',params={'game':GAME}).status_code,200)
            self.assertEqual(c.post('/api/games/requirements',json={'game':'https://example.com'}).status_code,404)
    def test_schema_addition_creates_verified_backup_and_preserves_rows(self):
        other=Path(self.temp.name)/'legacy.db';engine=create_engine('sqlite:///'+other.as_posix())
        try:
            with engine.begin() as c:c.exec_driver_sql('CREATE TABLE old_accounts(id INTEGER PRIMARY KEY,name TEXT)');c.exec_driver_sql("INSERT INTO old_accounts VALUES(1,'kept')")
            saved=ensure_schema(engine);self.assertTrue(saved.is_file());self.assertIsNone(ensure_schema(engine))
            with engine.connect() as c:self.assertEqual(c.exec_driver_sql('SELECT name FROM old_accounts').scalar(),'kept')
        finally:engine.dispose()
    def test_reversed_words_find_exact_game(self):
        r=search_games('33 expedition',5);self.assertEqual(r['items'][0]['name'],GAME);self.assertEqual(str(r['items'][0]['steam_app_id']),'1903340')
    def test_hardware_scores_are_not_modified(self):
        self.enqueue(now=NOW);task=claim(self.engine,'owner',NOW)
        with Session(self.engine) as db:before=list(db.execute(select(Hardware.id,Hardware.raw_score)))
        finish_task(self.engine,task,'owner',fixture(),1903340,NOW)
        with Session(self.engine) as db:self.assertEqual(list(db.execute(select(Hardware.id,Hardware.raw_score))),before)

class SteamWorkerTests(SteamFixture):
    def test_worker_downloads_once_then_cache_reuses(self):
        self.enqueue()
        class Fake:
            calls=0
            async def details(self,appid):self.calls+=1;return fixture()
            async def search(self,title):raise AssertionError('known AppID must not search')
        client=Fake();worker=Worker(self.engine,client)
        self.assertTrue(asyncio.run(worker.run_once()));self.assertFalse(asyncio.run(worker.run_once()))
        self.assertEqual(self.enqueue()['status'],'available');self.assertEqual(client.calls,1)
    def test_title_mismatch_is_not_imported(self):
        self.enqueue()
        class Fake:
            async def details(self,appid):return {**fixture(),'name':'A different game demo'}
        asyncio.run(Worker(self.engine,Fake()).run_once())
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(SteamRequirements)),0)
            self.assertEqual(db.scalar(select(Task.last_error)),'game_title_mismatch')
    def test_minimum_target_is_preserved_only_when_stated(self):
        from unittest.mock import patch
        minimum = {'target_fps': 60, 'target_resolution': '1080p', 'target_preset': 'low',
                   'rt': False, 'upscaling': 'off', 'frame_generation': False}
        state = {'requirements': {'minimum': minimum, 'recommended': {}}, 'source_url': 'https://store.steampowered.com/app/1/', 'last_checked_at': None}
        with patch('app.services.steam_storage.current_status', return_value=state):
            profile = enriched_profile({}, 'game')
        self.assertEqual(profile['minimum_developer_target']['fps'], 60)
        self.assertEqual(profile['minimum_developer_target']['preset'], 'low')
        minimum['target_fps'] = None
        with patch('app.services.steam_storage.current_status', return_value=state):
            self.assertNotIn('minimum_developer_target', enriched_profile({}, 'game'))

    def test_enriched_profile_reaches_existing_model_and_ignores_ram(self):
        self.enqueue();task=claim(self.engine,'owner');finish_task(self.engine,task,'owner',fixture(),1903340)
        @with_requirements
        def predict(payload,db):
            cpus=list(db.scalars(select(Hardware).where(Hardware.type=='CPU')));gpus=list(db.scalars(select(Hardware).where(Hardware.type=='GPU')))
            return predict_adaptive_fps(cpus[2],gpus[0],GAME,payload.settings,cpu_catalog=cpus,gpu_catalog=gpus)
        from types import SimpleNamespace
        with Session(self.engine) as db:
            a=predict(SimpleNamespace(game=GAME,settings={'resolution':'1080p','preset':'high'}),db)
            b=predict(SimpleNamespace(game=GAME,settings={'resolution':'1080p','preset':'high','ram_type':'DDR3','ram_channels':1,'ram_capacity_gb':4}),db)
        self.assertEqual(a['average_fps'],b['average_fps']);self.assertEqual(a['requirements_enrichment']['status'],'available')
        scenario=a['requirements_anchored_estimate'];self.assertTrue(scenario['available']);self.assertEqual(scenario['requirements']['source_url'],'https://store.steampowered.com/app/1903340/')

    def test_new_requirements_reach_1440p_and_4k_scenario(self):
        self.enqueue();task=claim(self.engine,'owner');finish_task(self.engine,task,'owner',fixture(),1903340)
        @with_requirements
        def predict(payload,db):
            cpus=list(db.scalars(select(Hardware).where(Hardware.type=='CPU')));gpus=list(db.scalars(select(Hardware).where(Hardware.type=='GPU')))
            return predict_adaptive_fps(cpus[2],gpus[0],GAME,payload.settings,cpu_catalog=cpus,gpu_catalog=gpus)
        from types import SimpleNamespace
        values=[]
        with Session(self.engine) as db:
            for resolution in ('1080p','1440p','4K'):
                r=predict(SimpleNamespace(game=GAME,settings={'resolution':resolution,'preset':'high'}),db)
                scenario=r.get('requirements_anchored_estimate') or {}
                self.assertTrue(scenario.get('available'),scenario)
                self.assertFalse(scenario.get('developer_target_used_as_measurement'))
                self.assertEqual(scenario['developer_target']['fps'],60)
                self.assertIsNone(r['average_fps'])
                values.append(scenario['scenario_fps'])
        self.assertGreaterEqual(values[0],values[1]);self.assertGreaterEqual(values[1],values[2])

    def test_cached_steam_pair_changes_full_system_fps_when_only_cpu_changes(self):
        from types import SimpleNamespace

        self.enqueue()
        task = claim(self.engine, 'owner')
        finish_task(self.engine, task, 'owner', fixture(), 1903340)

        @with_requirements
        def predict(payload, db):
            cpus = list(db.scalars(select(Hardware).where(Hardware.type == 'CPU')))
            gpus = list(db.scalars(select(Hardware).where(Hardware.type == 'GPU')))
            return predict_adaptive_fps(db.get(Hardware, payload.cpu_id), db.get(Hardware, 5),
                                        GAME, {'resolution': '1080p', 'preset': 'high'},
                                        cpu_catalog=cpus, gpu_catalog=gpus)

        with Session(self.engine) as db:
            slower = predict(SimpleNamespace(game=GAME, cpu_id=3), db)
            faster = predict(SimpleNamespace(game=GAME, cpu_id=1), db)
        self.assertIsNone(faster['average_fps'])
        self.assertIsNone(slower['average_fps'])
        self.assertGreater(faster['requirements_anchored_estimate']['scenario_fps'], slower['requirements_anchored_estimate']['scenario_fps'])
        self.assertFalse(faster['can_evaluate_target'])
        self.assertEqual(faster['requirements_anchored_estimate']['requirements']['source_url'],
                         'https://store.steampowered.com/app/1903340/')

    def test_missing_appid_search_verifies_exact_title_not_first_item(self):
        self.enqueue()
        class Fake:
            calls=[]
            async def search(self,title):
                self.calls.append('search')
                return {'items':[{'id':123,'name':GAME+' Deluxe Edition Upgrade','type':'app'},{'id':1903340,'name':GAME,'type':'app'}]}
            async def details(self,appid):
                self.calls.append(appid);return fixture()
        client=Fake()
        game={'id':self.gid,'name':GAME,'aliases':[]}
        with patch('app.workers.steam_requirements_worker.local_game',return_value=game):
            asyncio.run(Worker(self.engine,client).run_once())
        self.assertEqual(client.calls,['search',1903340])
        with Session(self.engine) as db:self.assertEqual(db.get(SteamRequirements,self.gid).app_id,1903340)
