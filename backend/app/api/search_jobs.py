from datetime import datetime, timedelta
from typing import Literal
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import update
from app.api.deps import DBSession
from app.db.models import SearchJob
from app.schemas.calculate import CalculateRequest
from app.services.builds import BuildRequest
from app.services.search_jobs import create_job, local_search_request, public_job
from app.services.auth_limits import client_ip, digest

router = APIRouter(prefix='/api/search-jobs', tags=['search'])


def job_owner(request, user_id=None):
    identity = f'user:{user_id}' if user_id is not None else client_ip(request)
    return digest('search-jobs:' + identity)


def request_owner(db, request):
    from app.api.account import current_user
    cookie = request.cookies.get('upgrade_session')
    if cookie:
        try:
            return job_owner(request, current_user(db, request, cookie).id)
        except HTTPException as error:
            if error.status_code != 401:
                raise
    return job_owner(request)


class JobRequest(BaseModel):
    kind: Literal['assemble', 'calculate', 'calculate_work']
    payload: dict
    client_request_id: str = Field(min_length=16, max_length=80, pattern=r'^[a-zA-Z0-9_-]+$')

    @model_validator(mode='after')
    def valid_payload(self):
        from app.api.calculate import WorkUpgradeRequest
        model = {'assemble': BuildRequest, 'calculate': CalculateRequest, 'calculate_work': WorkUpgradeRequest}[self.kind]
        self.payload = local_search_request(model.model_validate(self.payload)).model_dump(mode='json')
        return self


@router.post('', status_code=202)
def start(payload: JobRequest, db: DBSession, response: Response, request: Request):
    response.headers['Cache-Control'] = 'no-store'
    owner_key = request_owner(db, request)
    return create_job(db, payload.kind, payload.payload, payload.client_request_id, owner_key=owner_key)


@router.get('/{job_id}')
def get(job_id: str, db: DBSession, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return public_job(_get_job(job_id, db), db)


def _get_job(job_id, db):
    if len(job_id) != 48 or any(char not in '0123456789abcdef' for char in job_id):
        raise HTTPException(404, 'Поиск не найден или результат уже удалён')
    job = db.get(SearchJob, job_id)
    if job is None or (job.status not in ('queued', 'running') and job.updated_at < datetime.utcnow() - timedelta(days=1)):
        raise HTTPException(404, 'Поиск не найден или результат уже удалён')
    return job


@router.delete('/{job_id}')
def cancel(job_id: str, db: DBSession, response: Response, request: Request):
    response.headers['Cache-Control'] = 'no-store'
    job = _get_job(job_id, db)
    if job.owner_key not in (request_owner(db, request), job_owner(request)):
        raise HTTPException(404, 'Поиск не найден или результат уже удалён')
    owner_key = job.owner_key
    now = datetime.utcnow()
    db.execute(update(SearchJob).where(
        SearchJob.id == job_id, SearchJob.owner_key == owner_key, SearchJob.status.in_(['queued', 'running']),
    ).values(status='cancelled', progress='Поиск отменён', updated_at=now))
    db.commit()
    db.refresh(job)
    if job.status != 'cancelled':
        raise HTTPException(409, 'Поиск уже выполняется или завершён')
    return public_job(job, db)
