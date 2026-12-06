"""Local fixtures only: no store requests, production database or raw file execution."""
import unittest,tempfile
from pathlib import Path
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.db.base import Base,get_db
from app.db.models import User
from app.api.account import current_user
from app.api.shared_builds import router as shares

class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.engine=create_engine('sqlite:///'+str(Path(self.tmp.name)/'test.db'),connect_args={'check_same_thread':False})
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            db.add_all([User(id=1,email='one@example.test',name='One',password_hash='unused'),User(id=2,email='two@example.test',name='Two',password_hash='unused')]);db.commit()
        self.user=SimpleNamespace(id=1,email='one@example.test')
        app=FastAPI();app.include_router(shares)
        def dbs():
            with Session(self.engine) as db:yield db
        app.dependency_overrides[get_db]=dbs;app.dependency_overrides[current_user]=lambda:self.user
        self.app=app;self.client=TestClient(app)
        self.snapshot={'v':1,'parts':[{'category':'CPU','name':'Fixture CPU','price':1000,'url':'https://example.test/product','image_url':''}],'game':'Fixture Game','fps':100}
    def tearDown(self):self.client.close();self.engine.dispose();self.tmp.cleanup()
    def test_sharing_requires_authentication(self):
        del self.app.dependency_overrides[current_user]
        self.assertEqual(self.client.post('/api/shared-builds',json=self.snapshot).status_code,401)

    def test_shared_snapshot_is_saved_immutable_public_and_revocable_by_owner(self):
        first=self.client.post('/api/shared-builds',json=self.snapshot);self.assertEqual(first.status_code,201,first.text);token=first.json()['id']
        self.assertEqual(self.client.post('/api/shared-builds',json=self.snapshot).json()['id'],token)
        self.assertEqual(len(self.client.get('/api/shared-builds/mine').json()['items']),1)
        self.snapshot['fps']=200
        public=self.client.get('/api/shared-builds/'+token).json();self.assertEqual(public['snapshot']['fps'],100);self.assertNotIn('user_id',public)
        self.user=SimpleNamespace(id=2,email='two@example.test');self.assertEqual(self.client.delete('/api/shared-builds/'+token).status_code,404)
        self.user=SimpleNamespace(id=1,email='one@example.test');self.assertEqual(self.client.delete('/api/shared-builds/'+token).status_code,204);self.assertEqual(self.client.get('/api/shared-builds/'+token).status_code,404)
    def test_unsafe_links_and_huge_snapshot_rejected(self):
        self.snapshot['parts'][0]['url']='javascript:alert(1)'
        self.assertEqual(self.client.post('/api/shared-builds',json=self.snapshot).status_code,422)
        self.snapshot['parts'][0]['url']='https://example.test/product'
        self.snapshot['parts']*=33
        self.assertEqual(self.client.post('/api/shared-builds',json=self.snapshot).status_code,422)
if __name__=='__main__':unittest.main()
