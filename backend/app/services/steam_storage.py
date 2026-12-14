"""Local cache and bounded durable SQLite queue. No HTTP inside user requests."""
from __future__ import annotations
import hashlib,json,sqlite3
from contextlib import closing,contextmanager
from contextvars import ContextVar
from datetime import timedelta
from functools import wraps,lru_cache
from pathlib import Path
from uuid import uuid4
from sqlalchemy import delete,select,update,func,or_,and_,inspect
from sqlalchemy.orm import Session
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from app.db.models import SteamRequirements,SteamEnrichmentTask as Task,SteamSourceState as Source,Hardware
from app.core.config import settings
from app.core.price_time import db_now,as_utc,iso_utc
from app.services.game_catalog import catalog,key as game_key
from app.services.steam_parser import VERSION,parse_requirements,GPU_RE
from app.services.cpu_requirements import parse_cpu_requirement

_state=ContextVar('steam_requirement_context',default=None)
TABLES=(SteamRequirements.__table__,Task.__table__,Source.__table__)

def reset_requirements_cache_once(engine, revision):
    """Invalidate only Steam requirements and their jobs when the revision changes."""
    if not revision:
        return False
    marker = 'requirements-cache:' + revision
    with engine.begin() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        if conn.scalar(select(Source.source).where(Source.source == marker)) is not None:
            return False
        conn.execute(delete(Task).where(Task.task_type == 'requirements'))
        conn.execute(delete(SteamRequirements))
        conn.execute(insert(Source).values(source=marker))
    _indexed_recommended.cache_clear()
    return True


def wait_for_search_requirements(session_factory, game, on_wait, *, assembly=False):
    """Wait outside the calculation and outside any write transaction."""
    import time
    from app.services.search_budget import checkpoint

    if not settings.steam_requirements_enabled or not settings.steam_worker_enabled or local_game(game) is None:
        return None
    with session_factory() as db:
        state = request_requirements(db, game)
        if (assembly and state['refresh_pending'] and not state.get('requirements')
                and _local_ready(local_game(game), db)):
            return state
    deadline = time.monotonic() + settings.steam_search_wait_seconds
    if state['refresh_pending'] and not state.get('requirements'):
        on_wait('Проверяем требования игры в Steam')
        while state['refresh_pending'] and time.monotonic() < deadline:
            checkpoint()
            time.sleep(min(1.0, max(0, deadline - time.monotonic())))
            with session_factory() as db:
                state = read_status(db, game)
            if state.get('requirements'):
                break
    return state

@lru_cache(maxsize=16)
def _queue_engine(engine):
    # API sessions may already hold every pooled connection under concurrency.
    # A short-lived independent SQLite connection avoids nested pool starvation
    # without committing the caller's transaction or increasing the API pool.
    if engine.url.get_backend_name()!='sqlite' or not engine.url.database or engine.url.database==':memory:':
        return engine
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool
    return create_engine(engine.url,poolclass=NullPool,connect_args={'check_same_thread':False,'timeout':2})


def ensure_schema(engine):
    existing=set(inspect(engine).get_table_names())
    if all(table.name in existing for table in TABLES):return None
    saved=None
    filename=engine.url.database
    if engine.url.get_backend_name()=='sqlite' and filename and filename!=':memory:':
        source=Path(filename).resolve()
        if source.is_file() and source.stat().st_size:
            directory=source.parent/'backups';directory.mkdir(parents=True,exist_ok=True)
            saved=directory/('before-steam-'+uuid4().hex+'.db')
            try:
                with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(saved)) as dst:
                    src.backup(dst)
                    if dst.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RuntimeError('backup_integrity_failed')
            except Exception:
                saved.unlink(missing_ok=True);raise
    for table in TABLES:table.create(engine,checkfirst=True)
    return saved

@lru_cache(maxsize=1)
def _local_index():
    index_path=Path(__file__).resolve().parents[1]/'data/steam_game_index.json'
    if index_path.is_file():
        document=json.loads(index_path.read_text(encoding='utf-8'))
        games=document['games'] if document.get('version')==1 else catalog()
    else:games=catalog()
    ids={str(g['id']):g for g in games};names={}
    for g in ids.values():
        for name in [g['name'],*g.get('aliases',[])]:
            names.setdefault(game_key(name),[]).append(g)
    return ids,{k:v[0] for k,v in names.items() if len({str(g['id']) for g in v})==1}

def local_game(value):
    value=str(getattr(value,'value',value)).strip();ids,names=_local_index()
    return ids.get(value) or names.get(game_key(value))

@lru_cache(maxsize=2)
def _hardware_for_ready(engine,epoch):
    with Session(_queue_engine(engine)) as session:
        rows=list(session.scalars(select(Hardware).where(Hardware.type.in_(('CPU','GPU')),Hardware.raw_score>0)))
        from types import SimpleNamespace
        return tuple(SimpleNamespace(id=r.id,type=r.type,name=r.name,raw_score=r.raw_score) for r in rows)

@lru_cache(maxsize=2000)
def _indexed_recommended(engine,epoch,game_id):
    from app.services.steam_parser import match_level, split_requirements
    from app.services.external_fps_model import profiles_by_id
    game = local_game(game_id)
    rec = game.get('recommended_requirements') or {}
    if not isinstance(rec, dict) or not rec.get('cpu') or not rec.get('gpu'):
        return {}
    rows=_hardware_for_ready(engine,epoch)
    fields = split_requirements(f"<b>Processor:</b> {rec['cpu']} <b>Graphics:</b> {rec['gpu']}")
    # The compact Steam index omits memory. Use the same catalog record
    # only when its two model descriptions still match the index.
    profile = (profiles_by_id().get(game_id) or {}).get('recommended_requirements') or {}
    ram = profile.get('ram_gb')
    if (type(ram) is int and ram > 0
            and all(profile.get(key) == rec[key] for key in ('cpu', 'gpu'))):
        fields['ram_gb'] = ram
    # Offline developer targets, only for the corresponding indexed record.
    # Steam app 3357650 and the saved Steam fixture for app 1903340.
    targets = {
        'pcgb:pragmata-124136': ('balanced', '3357650'),
        'pcgb:clair-obscur-expedition-33-280622': ('high', '1903340'),
    }
    if game_id in targets and ram == 16 and fields.get('ram_gb') == 16:
        preset, app_id = targets[game_id]
        fields.update(target_preset=preset, target_resolution='1080p', target_fps=60,
                      target_source_url=f'https://store.steampowered.com/app/{app_id}/')
    return match_level(fields, [r for r in rows if r.type == 'CPU'], [r for r in rows if r.type == 'GPU'])

def _local_recommended(game, db):
    import time
    return _indexed_recommended(db.get_bind().engine, int(time.monotonic()//300), str(game['id']))

def _local_ready(game, db=None):
    return db is not None and bool(_local_recommended(game, db).get('fully_resolved'))

def recommended_reference(game, db):
    """Return ranking references only. Never infer FPS from hardware scores."""
    state = current_status(game) or {}
    level = (state.get('requirements') or {}).get('recommended') or {}
    source = state.get('source_url')
    def usable(data):
        return bool(data.get('fully_resolved') or
                    (data.get('cpu_match') or {}).get('reference_cpu_mark') and
                    (data.get('gpu_match') or {}).get('reference_gpu_mark'))
    if not usable(level):
        entry = local_game(game)
        if not entry:
            return None
        level = _local_recommended(entry, db)
        source = entry.get('source_url')
    if usable(level):
        cpu = level['cpu_match'].get('reference_cpu_mark')
        gpu = level['gpu_match'].get('reference_gpu_mark')
        if cpu and gpu and cpu > 0 and gpu > 0:
            vram = level.get('vram_gb_values') or []
            return {'game': game, 'source_url': source, 'cpu_mark': cpu, 'gpu_mark': gpu,
                    'cpu': level['cpu'], 'gpu': level['gpu'], 'ram_gb': level.get('ram_gb'),
                    'partial': not level.get('fully_resolved'),
                    'target_fps': level.get('target_fps'), 'target_resolution': level.get('target_resolution'),
                    'target_preset': level.get('target_preset'),
                    'target_source_url': level.get('target_source_url') or source,
                    'vram_gb_values': vram,
                    'vram_gb': vram[0] if len(vram) == 1 else None}
    return None

def _parsed(row):
    if not row:
        return None
    try:
        parsed = json.loads(row.parsed_json)
    except (ValueError, TypeError):
        return None
    if parsed and parsed.get('parser_version') == 'steam_requirements_v1':
        # Recover new fields from the existing snapshot without another Steam
        # request or a database write during a read-only status check.
        from app.services.steam_parser import split_requirements
        for key, html in (('minimum', row.minimum_html), ('recommended', row.recommended_html)):
            if html and parsed.get(key):
                fields = split_requirements(html)
                parsed[key].update(ram_gb=fields['ram_gb'], target_preset=fields['target_preset'])
        if parsed.get('official_target'):
            parsed['official_target']['preset'] = parsed['recommended']['target_preset']
    return parsed

def read_status(db,game):
    game=local_game(game)
    if game is None:return {'status':'unknown_game','game_id':None,'version':None}
    gid=str(game['id']);row=db.get(SteamRequirements,gid)
    task=db.scalar(select(Task).where(Task.game_id==gid,Task.task_type=='requirements'))
    parsed=_parsed(row)
    if row and parsed:
        status='available' if parsed.get('recommended',{}).get('cpu') and parsed.get('recommended',{}).get('gpu') else 'no_recommended'
    elif task and task.status in ('queued','running'):status=task.status
    elif task and task.status=='failed':status='failed'
    elif _local_ready(game,db):status='local_ready'
    else:status='not_requested'
    # Existing requirements stay usable while a refresh is pending or unavailable.
    return {'status':status,'game_id':gid,'game':game['name'],
        'steam_app_id':row.app_id if row else game.get('steam_app_id'),
        'source_url':row.source_url if row else game.get('source_url'),
        'source_type':'steam_developer_requirements' if row else 'local_catalog',
        'retrieved_at':iso_utc(row.retrieved_at) if row else None,
        'last_checked_at':iso_utc(row.last_checked_at) if row else None,
        'expires_at':iso_utc(row.expires_at) if row else None,
        'version':row.content_sha256 if row else None,'requirements':parsed,
        'task_status':task.status if task else None,'attempts':task.attempts if task else 0,
        'last_error':task.last_error if task else None,'poll_after_seconds':5,
        'refresh_pending':bool(task and task.status in ('queued','running'))}

def request_requirements(db,game,now=None):
    now=now or db_now();game=local_game(game)
    if game is None:raise ValueError('unknown_catalog_game')
    if not settings.steam_requirements_enabled:return {**read_status(db,game['id']),'status':'disabled'}
    row=db.get(SteamRequirements,str(game['id']))
    if row and row.expires_at>now:return read_status(db,game['id'])
    active=db.scalar(select(Task).where(Task.game_id==str(game['id']),Task.task_type=='requirements'))
    if active and active.status == 'queued' and active.priority < 0:
        with _queue_engine(db.get_bind().engine).begin() as conn:
            conn.execute(update(Task).where(Task.id == active.id, Task.priority < 0, Task.status == 'queued').values(priority=0))
    if active and (active.status in ('queued','running') or active.next_attempt_at>now):
        return read_status(db,game['id'])

    engine=_queue_engine(db.get_bind().engine);gid=str(game['id'])
    # A separate short transaction never commits the caller's account/build work.
    with engine.connect() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        old=conn.execute(select(Task).where(Task.game_id==gid,Task.task_type=='requirements')).mappings().first()
        if old and (old['status'] in ('queued','running') or old['next_attempt_at']>now):
            conn.commit()
        else:
            pending=conn.scalar(select(func.count()).select_from(Task).where(Task.status.in_(('queued','running'))))
            if pending>=settings.steam_max_pending:
                conn.commit();return {**read_status(db,gid),'status':'queue_full'}
            values={'priority':0,'status':'queued','attempts':0,'next_attempt_at':now,'updated_at':now,'lease_owner':None,'lease_expires_at':None,'last_error':None}
            if old:conn.execute(update(Task).where(Task.id==old['id']).values(**values))
            else:conn.execute(insert(Task).values(game_id=gid,task_type='requirements',created_at=now,**values))
            conn.commit()
    db.expire_all()
    return read_status(db,gid)

def queue_catalog_batch(engine, game_ids=None, now=None):
    """Fill a small low-priority batch. Keep capacity for interactive requests."""
    now = now or db_now()
    ids = _local_index()[0] if game_ids is None else game_ids
    with engine.begin() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        pending = conn.scalar(select(func.count()).select_from(Task).where(Task.status.in_(('queued', 'running'))))
        slots = min(32, settings.steam_max_pending - max(1, settings.steam_max_pending // 4) - pending)
        if slots <= 0:
            return 0
        existing = dict(conn.execute(select(Task.game_id, Task.status).where(Task.task_type == 'requirements')).all())
        fresh = set(conn.scalars(select(SteamRequirements.game_id).where(SteamRequirements.expires_at > now)))
        selected = [gid for gid in ids if gid not in existing and gid not in fresh][:slots]
        # Give previously unseen titles the first pass, then refresh oldest due tasks.
        if len(selected) < slots:
            due = conn.scalars(select(Task.game_id).where(
                Task.task_type == 'requirements', Task.status.in_(('completed', 'failed')),
                Task.next_attempt_at <= now,
                ~Task.game_id.in_(select(SteamRequirements.game_id).where(SteamRequirements.expires_at > now))
            ).order_by(Task.updated_at, Task.id))
            for gid in due:
                if gid in ids:
                    selected.append(gid)
                    if len(selected) == slots:
                        break
        for gid in selected:
            values = dict(priority=-1, status='queued', attempts=0, next_attempt_at=now,
                          updated_at=now, last_error=None, lease_owner=None, lease_expires_at=None)
            conn.execute(insert(Task).values(game_id=gid, task_type='requirements', created_at=now, **values)
                         .on_conflict_do_update(index_elements=['game_id', 'task_type'], set_=values))
        return len(selected)


def claim(engine,owner,now=None):
    now=now or db_now()
    ready=or_(and_(Task.status=='queued',Task.next_attempt_at<=now),and_(Task.status=='running',Task.lease_expires_at<=now))
    with engine.connect() as conn:
        if conn.scalar(select(Task.id).where(ready).limit(1)) is None:
            return None
    with engine.connect() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        conn.execute(update(Task).where(Task.status=='running',Task.lease_expires_at<=now,Task.attempts>=settings.steam_max_attempts).values(status='failed',lease_owner=None,lease_expires_at=None,last_error='lease_attempts_exhausted',next_attempt_at=now+timedelta(days=1)))
        task_id=conn.scalar(select(Task.id).where(ready,Task.attempts<settings.steam_max_attempts).order_by(Task.priority.desc(),Task.created_at).limit(1))
        if task_id is None:conn.commit();return None
        row=conn.execute(update(Task).where(Task.id==task_id,ready).values(status='running',lease_owner=owner,
            lease_expires_at=now+timedelta(seconds=120),attempts=Task.attempts+1,updated_at=now).returning(*Task.__table__.c)).mappings().first()
        conn.commit();return dict(row) if row else None

def reserve_request(engine,now=None):
    now=now or db_now()
    with engine.connect() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        row=conn.execute(select(Source).where(Source.source=='steam_store')).mappings().first()
        dates=[row[k] for k in ('next_request_at','cooldown_until') if row and row[k] and row[k]>now]
        if dates:conn.commit();return max((d-now).total_seconds() for d in dates)
        conn.execute(insert(Source).values(source='steam_store',next_request_at=now+timedelta(seconds=settings.steam_request_interval_seconds)).on_conflict_do_update(
            index_elements=['source'],set_={'next_request_at':now+timedelta(seconds=settings.steam_request_interval_seconds)}))
        conn.commit();return 0

def fail_task(engine,task,owner,error,now=None):
    now=now or db_now();code=error.code;attempts=task['attempts']
    delay=max(error.retry_after,30*2**max(0,attempts-1))
    if code=='http_403':delay=max(delay,86400)
    if code in ('app_not_found','appid_not_uniquely_resolved','not_base_game','game_title_mismatch'):delay=max(delay,settings.steam_negative_cache_days*86400)
    terminal=not error.transient or attempts>=settings.steam_max_attempts
    if terminal:delay=max(delay,86400)
    with engine.begin() as conn:
        conn.execute(update(Task).where(Task.id==task['id'],Task.lease_owner==owner).values(
            status='failed' if terminal else 'queued',lease_owner=None,lease_expires_at=None,
            next_attempt_at=now+timedelta(seconds=delay),updated_at=now,last_error=code))
        if code in ('http_403','http_429'):
            conn.execute(insert(Source).values(source='steam_store',cooldown_until=now+timedelta(seconds=delay),last_error=code).on_conflict_do_update(
                index_elements=['source'],set_={'cooldown_until':now+timedelta(seconds=delay),'last_error':code}))

def finish_task(engine,task,owner,data,appid,now=None):
    now=now or db_now()
    with Session(engine) as db:
        current=db.get(Task,task['id'])
        if not current or current.lease_owner!=owner or current.status!='running' or current.lease_expires_at<=now:return None
        cpus=list(db.scalars(select(Hardware).where(Hardware.type=='CPU',Hardware.raw_score>0)))
        gpus=list(db.scalars(select(Hardware).where(Hardware.type=='GPU',Hardware.raw_score>0)))
        parsed=parse_requirements(data,cpus,gpus)
        rec=parsed['recommended'];has_recommended=bool(rec.get('cpu') and rec.get('gpu'))
        row=db.get(SteamRequirements,task['game_id']) or SteamRequirements(game_id=task['game_id'])
        old=_parsed(row) or {}
        # A temporarily empty or less-complete payload cannot erase good stored requirements.
        def quality(snapshot):
            return tuple((bool(snapshot.get(level, {}).get('fully_resolved')),
                          sum(bool(snapshot.get(level, {}).get(field)) for field in ('cpu', 'gpu')))
                         for level in ('recommended', 'minimum'))
        if not old or quality(parsed)>=quality(old):
            raw=data.get('pc_requirements');raw=raw if isinstance(raw,dict) else {}
            stored={**parsed,**{kind:{k:v for k,v in parsed[kind].items() if k!='raw_html'} for kind in ('minimum','recommended')}}
            canonical=json.dumps(stored,sort_keys=True,ensure_ascii=False)
            row.app_id=appid;row.title=data.get('name','');row.minimum_html=parsed['minimum']['raw_html'];row.recommended_html=parsed['recommended']['raw_html']
            row.parsed_json=canonical;row.parsing_status=parsed['parsing_status'];row.match_confidence=parsed['match_confidence']
            row.parser_version=VERSION;row.content_sha256=hashlib.sha256(canonical.encode()).hexdigest()
            row.source_url='https://store.steampowered.com/app/'+str(appid)+'/';row.retrieved_at=now
        row.last_checked_at=now
        row.expires_at=now+timedelta(days=settings.steam_cache_days if has_recommended else settings.steam_negative_cache_days)
        db.add(row);current.status='completed';current.lease_owner=None;current.lease_expires_at=None;current.updated_at=now;current.last_error=None
        db.commit();return parsed

def enriched_profile(base, game=None):
    current=current_status(game)
    if not current or not current.get('requirements'):return base
    parsed=current['requirements'];result=dict(base or {})
    for level in ('minimum','recommended'):
        fields=parsed.get(level,{})
        if fields.get('fully_resolved'):
            result[level+'_requirements']={'cpu':fields['cpu'],'gpu':' or '.join(m['name'] for m in fields['gpu_match']['resolved_models']),
                                           'ram_gb':fields.get('ram_gb'), 'vram_gb_values':fields.get('vram_gb_values', [])}
    result['developer_target']=parsed.get('official_target')
    minimum = parsed.get('minimum') or {}
    if minimum.get('target_fps') is not None:
        result['minimum_developer_target'] = {
            'fps': minimum['target_fps'], 'resolution': minimum.get('target_resolution'),
            'preset': minimum.get('target_preset'), 'rt': minimum.get('rt'),
            'upscaling': minimum.get('upscaling'), 'frame_generation': minimum.get('frame_generation'),
            'source_type': 'developer_stated_target_not_measurement',
        }
    result['requirements_sources'] = {
        level: {'source_url': current['source_url'], 'license': None,
                'snapshot_date': current['last_checked_at']}
        for level in ('minimum', 'recommended') if parsed.get(level, {}).get('fully_resolved')
    }
    result['steam_requirements']=current
    return result

def current_status(game=None):
    state = _state.get()
    if state is None or game is None:
        return state
    match = local_game(game)
    return state if match and str(match['id']) == state.get('game_id') else None

def with_requirements(function):
    @wraps(function)
    def wrapped(*args,**kwargs):
        payload=args[0] if args else kwargs.get('payload');db=args[1] if len(args)>1 else kwargs.get('db')
        token=None
        uses_game = payload is not None and getattr(payload, 'workload', 'gaming') == 'gaming'
        if _state.get() is None and isinstance(db, Session) and uses_game and settings.steam_requirements_enabled:
            try:
                game=local_game(payload.game)
                if game:token=_state.set(request_requirements(db,game['id']))
            except SQLAlchemyError:
                # Old isolated test schemas and a temporarily unavailable queue must not break FPS.
                pass
        try:return function(*args,**kwargs)
        finally:
            if token is not None:_state.reset(token)
    return wrapped
