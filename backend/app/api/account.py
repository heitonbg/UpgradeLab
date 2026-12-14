import hashlib
import hmac
import json
import secrets
import re
from datetime import datetime, timedelta
from typing import Annotated
from threading import BoundedSemaphore

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, delete, func, update
from sqlalchemy.exc import IntegrityError
from app.api.deps import DBSession
from app.db.models import User, LoginSession, SavedBuild, PasswordReset
from app.schemas.calculate import CalculateRequest
from app.core.config import settings
from app.core.price_time import iso_utc, db_now
from app.services.builds import BuildRequest, assemble
from app.services import auth_limits

router = APIRouter(prefix="/api", tags=["account"])


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)
    remember_me: bool = True
    challenge_token: str | None = Field(default=None, min_length=64, max_length=64, pattern=r'^[a-f0-9]+$')
    challenge_nonce: str | None = Field(default=None, min_length=1, max_length=12, pattern=r'^[0-9]+$')

    @field_validator("email")
    @classmethod
    def valid_email(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value) or value.endswith("@identity.invalid"):
            raise ValueError("Укажите корректный email")
        return value


class Registration(Credentials):
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(min_length=2, max_length=80)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if len(value.strip()) < 2:
            raise ValueError("Введите имя")
        return value.strip()


_password_slot = BoundedSemaphore(1)


def password_hash(password, salt):
    versioned = salt.startswith('v2$')
    raw_salt = salt[3:] if versioned else salt
    with _password_slot:
        return hashlib.scrypt(password.encode(), salt=bytes.fromhex(raw_salt),
                              n=2**15 if versioned else 2**14, r=8, p=3 if versioned else 1,
                              maxmem=64 * 1024**2).hex()


def new_password_hash(password):
    salt = 'v2$' + secrets.token_hex(16)
    return salt + ':' + password_hash(password, salt)


def require_write_origin(request: Request):
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    origin = request.headers.get("origin")
    if not origin and settings.cookie_samesite == "none":
        raise HTTPException(403, "Укажите источник запроса")
    allowed = set(settings.cors_origins_list)
    allowed.add(str(request.base_url).rstrip("/"))
    if settings.backend_url:
        allowed.add(settings.backend_url.rstrip("/"))
    if origin and origin not in allowed:
        raise HTTPException(403, "Недопустимый источник запроса")


def current_user(db: DBSession, request: Request, upgrade_session: str | None = Cookie(default=None)):
    require_write_origin(request)
    token = hashlib.sha256((upgrade_session or "").encode()).hexdigest()
    session = db.get(LoginSession, token)
    if not session or session.expires_at <= datetime.utcnow():
        raise HTTPException(401, "Войдите в аккаунт")
    user = db.get(User, session.user_id)
    if not user:
        raise HTTPException(401, "Войдите в аккаунт")
    return user


AuthUser = Annotated[User, Depends(current_user)]


def public_user(user):
    return {"id": user.id, "name": user.name, "email": user.email}


def sign_in(db, user, response, remember=True):
    token = secrets.token_urlsafe(32)
    db.execute(delete(LoginSession).where(LoginSession.expires_at <= datetime.utcnow()))
    db.add(LoginSession(token_hash=hashlib.sha256(token.encode()).hexdigest(), user_id=user.id,
                        expires_at=datetime.utcnow() + timedelta(days=30 if remember else 1)))
    db.commit()
    response.set_cookie("upgrade_session", token, httponly=True, samesite=settings.cookie_samesite,
                        secure=settings.cookie_secure, max_age=2592000 if remember else None, path="/")
    response.headers["Cache-Control"] = "no-store"
    return public_user(user)


@router.post("/auth/register", status_code=201)
def register(payload: Registration, db: DBSession, response: Response, request: Request):
    require_write_origin(request)
    auth_limits.enforce(db,[
        ('register-ip:'+auth_limits.client_ip(request),settings.auth_register_ip_limit,settings.auth_register_window_seconds),
        ('register-account:'+payload.email,settings.auth_register_account_limit,settings.auth_register_window_seconds)])
    user = User(email=payload.email, name=payload.name, password_hash=new_password_hash(payload.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Этот email уже зарегистрирован")
    return sign_in(db, user, response, payload.remember_me)


@router.post("/auth/login")
def login(payload: Credentials, db: DBSession, response: Response, request: Request):
    require_write_origin(request)
    auth_limits.login_attempt(db,request,payload.email,payload.challenge_token,payload.challenge_nonce)
    user = db.scalar(select(User).where(User.email == payload.email))
    original = user.password_hash if user else 'v2$' + '00' * 16 + ':' + '00' * 64
    salt, expected = original.split(':')
    legacy = not salt.startswith('v2$')
    candidate = password_hash(payload.password, salt)
    upgraded = new_password_hash(payload.password) if legacy else None
    valid = hmac.compare_digest(candidate, expected)
    if not user or not valid:
        raise HTTPException(401, "Неверный email или пароль")
    if upgraded:
        changed = db.execute(update(User).where(User.id == user.id, User.password_hash == original)
                             .values(password_hash=upgraded))
        if changed.rowcount != 1:
            db.rollback()
            raise HTTPException(401, "Неверный email или пароль")
    return sign_in(db, user, response, payload.remember_me)


@router.get("/auth/me")
def me(user: AuthUser, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return public_user(user)


class ProfileUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=80)


class PasswordUpdate(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


@router.patch("/auth/profile")
def update_profile(payload: ProfileUpdate, db: DBSession, user: AuthUser):
    if len(payload.name.strip()) < 2:
        raise HTTPException(422, "Имя должно содержать хотя бы два символа")
    user.name = payload.name.strip()
    db.commit()
    return public_user(user)


@router.post("/auth/password")
def update_password(payload: PasswordUpdate, db: DBSession, user: AuthUser, response: Response, request: Request):
    auth_limits.enforce(db,[
        ('password-ip:'+auth_limits.client_ip(request),settings.auth_password_ip_limit,settings.auth_password_window_seconds),
        ('password-user:'+str(user.id),settings.auth_password_account_limit,settings.auth_password_window_seconds)])
    salt, expected = user.password_hash.split(":")
    if not hmac.compare_digest(password_hash(payload.current_password, salt), expected):
        raise HTTPException(400, "Текущий пароль указан неверно")
    user.password_hash = new_password_hash(payload.new_password)
    db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
    db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
    return sign_in(db, user, response)


@router.post("/auth/logout", status_code=204)
def logout(db: DBSession, user: AuthUser, response: Response, upgrade_session: str | None = Cookie(default=None)):
    session = db.get(LoginSession, hashlib.sha256((upgrade_session or "").encode()).hexdigest())
    if session:
        db.delete(session)
        db.commit()
    response.delete_cookie("upgrade_session", path="/", secure=settings.cookie_secure, samesite=settings.cookie_samesite)


@router.get("/builds")
def builds(db: DBSession, user: AuthUser, response: Response):
    response.headers["Cache-Control"] = "no-store"
    from app.services.saved_prices import saved_build_views
    return saved_build_views(db, db.scalars(select(SavedBuild).where(
        SavedBuild.user_id == user.id).order_by(SavedBuild.id.desc())))


@router.get("/builds/page")
def builds_page(db: DBSession, user: AuthUser, response: Response,
                page: int = Query(1, ge=1, le=100000), size: int = Query(10, ge=1, le=100)):
    from app.services.saved_prices import saved_build_views

    response.headers["Cache-Control"] = "no-store"
    owner = SavedBuild.user_id == user.id
    total = db.scalar(select(func.count()).select_from(SavedBuild).where(owner))
    rows = db.scalars(select(SavedBuild).where(owner).order_by(SavedBuild.id.desc()).offset((page - 1) * size).limit(size))
    return {'items': saved_build_views(db, rows), 'total': total}


@router.post("/builds", status_code=201)
def save_build(payload: BuildRequest | CalculateRequest, db: DBSession, user: AuthUser):
    from app.api.calculate import _direct_calculation, calculate_direct
    result = (_direct_calculation(assemble, payload, db) if isinstance(payload, BuildRequest)
              else calculate_direct(payload.model_copy(update={'refresh_avito_prices': False}), db).model_dump(mode="json"))
    return persist_build(db, user, payload.model_dump(mode="json"), result)


class SelectedBuild(BaseModel):
    job_id: str = Field(pattern=r'^[a-f0-9]{48}$')
    alternative: int | None = Field(default=None, ge=0)


@router.post("/builds/selection", status_code=201)
def save_selection(payload: SelectedBuild, db: DBSession, user: AuthUser, request: Request):
    from app.api.search_jobs import job_owner
    from app.db.models import SearchJob
    from app.services.result_access import current_result_many

    job = db.get(SearchJob, payload.job_id)
    owners = (job_owner(request, user.id), job_owner(request))
    if not job or job.owner_key not in owners or job.status != 'completed' or not job.result:
        raise HTTPException(404, 'Результат подбора не найден')
    if job.updated_at < db_now() - timedelta(days=1):
        raise HTTPException(404, 'Срок хранения результата истёк')
    result = json.loads(job.result)
    config = json.loads(job.payload)
    if job.kind == 'calculate_work':
        options = result.get('options') or []
        if payload.alternative is None or payload.alternative >= len(options):
            raise HTTPException(422, 'Выберите деталь для рабочего апгрейда')
        option = options[payload.alternative]
        result = {'status': 'draft', 'parts': option.get('parts') or [option],
                  'total_price': option['price']}
        config['scenario'] = 'work_upgrade'
    elif payload.alternative is not None:
        alternatives = result.get('alternatives') or []
        if job.kind != 'assemble' or payload.alternative >= len(alternatives):
            raise HTTPException(422, 'Вариант сборки не найден')
        result = alternatives[payload.alternative]
    if not current_result_many(db, result, assembly=job.kind == 'assemble'):
        raise HTTPException(409, 'Предложения или сведения о совместимости изменились. Повторите поиск.')
    return persist_build(db, user, config, result)


def persist_build(db, user, config, result):
    if result.get('status') == 'partial':
        raise HTTPException(400, 'Полная сборка пока не найдена. Для сохранения выберите готовую конфигурацию после подбора.')
    config = {**config, **result.get('actual_config', {})}
    from app.services.saved_prices import capture_snapshot
    build = SavedBuild(user_id=user.id, created_at=db_now(), data=json.dumps({"config": config, "result": result,
        "price_snapshot": capture_snapshot(db, result)}, ensure_ascii=False, default=str))
    db.add(build)
    db.commit()
    return {"id": build.id}


@router.post("/builds/{build_id}/prices")
def check_saved_prices(build_id: int, db: DBSession, user: AuthUser, response: Response):
    """No external requests: source permissions are not confirmed for UpgradeLab."""
    build = db.get(SavedBuild, build_id)
    if not build or build.user_id != user.id:
        raise HTTPException(404, "Сборка не найдена")
    response.headers["Cache-Control"] = "no-store"
    from app.services.saved_prices import saved_build_view
    return saved_build_view(db, build)


@router.delete("/builds/{build_id}", status_code=204)
def delete_build(build_id: int, db: DBSession, user: AuthUser):
    build = db.get(SavedBuild, build_id)
    if not build or build.user_id != user.id:
        raise HTTPException(404, "Сборка не найдена")
    db.delete(build)
    db.commit()
