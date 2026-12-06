import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.db.base import Base
from app.db.models import SearchJob
from app.services.search_jobs import create_job, run_job, public_job, recover_jobs
from app.api.search_jobs import JobRequest
from fastapi import HTTPException
from pydantic import ValidationError


class SearchJobsTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.engine=create_engine('sqlite:///'+(Path(self.directory.name)/'jobs.db').as_posix())
        Base.metadata.create_all(self.engine)
        self.sessions=sessionmaker(bind=self.engine)
        self.db=self.sessions()
        self.worker=patch('app.services.search_jobs.executor.submit').start()
        self.factory=patch('app.services.search_jobs.SessionLocal',self.sessions).start()

    def test_owner_quota_preserves_idempotent_retry_and_room_for_other_client(self):
        first = create_job(self.db, 'assemble', {}, 'request1', owner_key='owner-a')
        create_job(self.db, 'assemble', {}, 'request2', owner_key='owner-a')
        self.assertEqual(create_job(self.db, 'assemble', {}, 'request1', owner_key='owner-a')['id'], first['id'])
        with self.assertRaises(HTTPException) as error:
            create_job(self.db, 'assemble', {}, 'request3', owner_key='owner-a')
        self.assertEqual(error.exception.status_code, 429)
        self.assertEqual(error.exception.headers['Retry-After'], '10')
        self.assertNotEqual(create_job(self.db, 'assemble', {}, 'request1', owner_key='owner-b')['id'], first['id'])
        self.db.get(SearchJob, first['id']).status = 'completed'
        self.db.commit()
        self.assertEqual(create_job(self.db, 'assemble', {}, 'request3', owner_key='owner-a')['status'], 'queued')

    def tearDown(self):
        patch.stopall();self.db.close();self.engine.dispose();self.directory.cleanup()

    def create(self, nonce='x'*20):
        return create_job(self.db,'calculate',{'cpu_id':1,'gpu_id':2,'game':'CS2','mode':'1080p_low'},nonce)

    def test_retry_after_lost_post_response_reuses_same_job(self):
        first=self.create();again=self.create()
        self.assertEqual(first['id'],again['id'])
        self.assertEqual(self.worker.call_count,1)
        self.assertEqual(len(list(self.db.scalars(select(SearchJob)))),1)

    def test_completed_result_survives_new_database_session(self):
        job=self.create()
        with patch('app.api.calculate.post_calculate',return_value={'budget':50000,'status':'partial','parts':[]}):
            run_job(job['id'])
        self.db.close()
        with self.sessions() as db:
            saved=public_job(db.get(SearchJob,job['id']))
        self.assertEqual(saved['status'],'completed')
        self.assertEqual(saved['result']['budget'],50000)
        self.assertEqual(saved['result']['parts'],[])
        self.assertGreaterEqual(saved['timings']['queue_wait_ms'], 0)
        self.assertGreaterEqual(saved['timings']['compute_ms'], 0)

    def test_polling_many_offers_uses_bounded_queries(self):
        from app.db.models import Hardware, Listing, ListingOwner, User, StoreOffer
        from app.services.search_jobs import public_job
        from datetime import datetime
        self.db.add(User(id=1,email='seller@example.test',name='Seller',password_hash='fixture'))
        self.db.add(Hardware(id=1,type='GPU',name='GeForce RTX 5060',raw_score=20000,normalized_score=50,vram=8))
        parts=[]
        for index in range(20):
            listing=Listing(id=index+1,title=f'GeForce RTX 5060 8GB {index}',condition='Б/У',price='18000',
                contact='test',listing_type='sale',publication_status='active',category='GPU',hardware_id=1,
                availability_confirmed_at=datetime.utcnow())
            self.db.add(listing);self.db.flush();self.db.add(ListingOwner(listing_id=listing.id,user_id=1))
            offer=StoreOffer(source='dns',url=f'https://example.test/{index}',name=listing.title,category='GPU',
                price_rub=18000,condition='used',hardware_id=1,observed_at=datetime.utcnow(),origin='product_page',attributes='{}')
            self.db.add(offer);self.db.flush();parts.append({'offer_id':offer.id,'price':18000})
        job=SearchJob(id='b'*48,request_key='request',kind='assemble',payload='{}',status='completed',
            progress='done',result=json.dumps({'parts':parts}))
        self.db.add(job);self.db.commit()
        statements=[]
        from sqlalchemy import event
        event.listen(self.engine,'before_cursor_execute',lambda *args:statements.append(args[2]))
        response=public_job(job,self.db)
        self.assertEqual(response['status'],'completed')
        self.assertLessEqual(len(statements),8)

    def test_failure_is_saved_as_a_result_instead_of_closing_http_connection(self):
        job=self.create()
        with patch('app.api.calculate.post_calculate',side_effect=HTTPException(400,'Неподходящий CPU')),patch(
                'app.services.search_jobs.logger.exception'):
            run_job(job['id'])
        self.db.expire_all();saved=public_job(self.db.get(SearchJob,job['id']))
        self.assertEqual(saved['status'],'failed')
        self.assertEqual(saved['error'],'Неподходящий CPU')

    def test_queue_is_bounded_on_small_hosting(self):
        for index in range(4):self.create(str(index)*20)
        with self.assertRaises(HTTPException) as error:self.create('z'*20)
        self.assertEqual(error.exception.status_code,429)

    def test_restart_reports_interrupted_search_and_keeps_completed_results(self):
        first=self.create('a'*20);second=self.create('b'*20)
        self.db.get(SearchJob,first['id']).status='running'
        done=self.db.get(SearchJob,second['id']);done.status='completed';done.result='{"ok":true}'
        self.db.commit();recover_jobs();self.db.expire_all()
        self.assertEqual(self.db.get(SearchJob,first['id']).status,'failed')
        self.assertEqual(json.loads(self.db.get(SearchJob,second['id']).result),{'ok':True})

    def test_bad_payload_is_rejected_before_job_is_queued(self):
        with self.assertRaises(ValidationError):
            JobRequest(kind='assemble',payload={'budget':50000},client_request_id='x'*20)

    def test_http_returns_job_before_worker_finishes_and_polling_gets_result(self):
        import time
        from threading import Event
        from concurrent.futures import ThreadPoolExecutor
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.search_jobs import router
        from app.db.base import get_db
        started, release = Event(), Event()
        def calculate(*args):
            started.set()
            release.wait(3)
            return {'status':'partial','budget':50000,'parts':[]}
        def database():
            with self.sessions() as db:yield db
        app=FastAPI();app.include_router(router);app.dependency_overrides[get_db]=database
        with ThreadPoolExecutor(max_workers=1) as worker,patch('app.api.calculate.post_calculate',side_effect=calculate):
            self.worker.side_effect=lambda fn,job_id:worker.submit(fn,job_id)
            try:
                with TestClient(app) as client:
                    when=time.monotonic()
                    response=client.post('/api/search-jobs',json={'kind':'calculate','client_request_id':'http'*8,
                        'payload':{'cpu_id':1,'gpu_id':2,'game':'CS2','mode':'1080p_low','budget':50000}})
                    self.assertEqual(response.status_code,202,response.text)
                    self.assertLess(time.monotonic()-when,1)
                    self.assertTrue(started.wait(1))
                    path='/api/search-jobs/'+response.json()['id']
                    self.assertEqual(client.get(path).json()['status'],'running')
                    release.set()
                    for _ in range(30):
                        data=client.get(path).json()
                        if data['status']=='completed':break
                        time.sleep(.02)
                    self.assertEqual(data['status'],'completed',data)
                    self.assertEqual(data['result']['budget'],50000)
            finally:release.set()


    def test_only_owner_cancels_queued_jobs_and_worker_skips_them(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.search_jobs import router
        from app.db.base import get_db

        def database():
            with self.sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_db] = database
        def client_from(address):
            async def asgi(scope, receive, send):
                if scope['type'] == 'http':
                    scope = {**scope, 'client': (address, 5000)}
                await app(scope, receive, send)
            return TestClient(asgi)

        with client_from('127.0.0.2') as owner, client_from('127.0.0.3') as other:
            payload = {'kind': 'calculate', 'client_request_id': 'cancel' * 4,
                       'payload': {'cpu_id': 1, 'gpu_id': 2, 'game': 'CS2', 'mode': '1080p_low'}}
            job_id = owner.post('/api/search-jobs', json=payload).json()['id']
            path = '/api/search-jobs/' + job_id
            self.assertEqual(other.delete(path).status_code, 404)
            self.assertEqual(owner.delete(path).json()['status'], 'cancelled')
            with patch('app.api.calculate.post_calculate') as operation:
                run_job(job_id)
            operation.assert_not_called()
            self.assertEqual(owner.get(path).json()['status'], 'cancelled')

    def test_direct_calculation_respects_the_shared_compute_slot(self):
        from app.api.calculate import _direct_calculation
        from app.services.search_jobs import compute_slot

        with compute_slot, self.assertRaises(HTTPException) as error:
            _direct_calculation(lambda *_: self.fail('unexpected computation'), None, self.db)
        self.assertEqual(error.exception.status_code, 429)
        self.assertEqual(error.exception.headers['Retry-After'], '5')
        self.assertEqual(_direct_calculation(lambda *_: 'ok', None, self.db), 'ok')
