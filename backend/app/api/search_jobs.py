from datetime import datetime
from typing import Literal
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import update
from app.api.deps import DBSession
from app.db.models import SearchJob
from app.schemas.calculate import CalculateRequest
from app.services.builds import BuildRequest
from app.services.search_jobs import create_job, public_job
from app.services.auth_limits import client_ip, digest

router = APIRouter(prefix='/api/search-jobs', tags=['search'])


class JobRequest(BaseModel):
    kind: Literal['assemble', 'calculate']
    payload: dict
    client_request_id: str = Field(min_length=16, max_length=80, pattern=r'^[a-zA-Z0-9_-]+$')

    @model_validator(mode='after')
    def valid_payload(self):
        model = BuildRequest if self.kind == 'assemble' else CalculateRequest
        self.payload = model.model_validate(self.payload).model_dump(mode='json')
        return self


@router.post('', status_code=202)
def start(payload: JobRequest, db: DBSession, response: Response, request: Request):
    response.headers['Cache-Control'] = 'no-store'
    owner_key = digest("search-jobs:" + client_ip(request))
    return create_job(db, payload.kind, payload.payload, payload.client_request_id, owner_key=owner_key)


@router.get('/{job_id}')
def get(job_id: str, db: DBSession, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return public_job(_get_job(job_id, db), db)


def _get_job(job_id, db):
    if len(job_id) != 48 or any(char not in '0123456789abcdef' for char in job_id):
        raise HTTPException(404, 'Поиск не найден или результат уже удалён')
    job = db.get(SearchJob, job_id)
    if job is None:
        raise HTTPException(404, 'Поиск не найден или результат уже удалён')
    return job


@router.delete('/{job_id}')
def cancel(job_id: str, db: DBSession, response: Response, request: Request):
    response.headers['Cache-Control'] = 'no-store'
    job = _get_job(job_id, db)
    owner_key = digest("search-jobs:" + client_ip(request))
    if job.owner_key != owner_key:
        raise HTTPException(404, 'Поиск не найден или результат уже удалён')
    now = datetime.utcnow()
    db.execute(update(SearchJob).where(
        SearchJob.id == job_id, SearchJob.owner_key == owner_key, SearchJob.status == 'queued',
    ).values(status='cancelled', progress='Поиск отменён', updated_at=now, finished_at=now))
    db.commit()
    db.refresh(job)
    if job.status != 'cancelled':
        raise HTTPException(409, 'Поиск уже выполняется или завершён')
    return public_job(job, db)
