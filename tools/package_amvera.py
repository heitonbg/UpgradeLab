"""Build two clean Code archives with independent roots and validated manifests."""
import argparse,hashlib,json,re
from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED
ROOT=Path(__file__).resolve().parents[1]
SKIP={'.git','.venv','venv','node_modules','dist','build','coverage','__pycache__','.artifacts','.pytest_cache','storage','uploads','tests','price_data','fixtures'}
EXT={'.db','.sqlite','.sqlite3','.xlsx','.xls','.ods','.log','.pyc','.zip','.pem','.key'}
BACKEND_FILES={'amvera.yml','Dockerfile','.dockerignore','requirements.txt','requirements-browser.txt','seed_data.json','price_data.json'}
FRONTEND_FILES={'amvera.yml','package.json','package-lock.json','index.html','vite.config.js','postcss.config.js','tailwind.config.js'}
BACKEND_GUIDE="""# Backend Amvera — текущий релиз

Распакуйте содержимое этого ZIP прямо в корень Code backend-проекта (не в дополнительную вложенную папку). Среда Docker. Перед обновлением сделайте резервную копию Data. ZIP не содержит SQLite, прайсов или секретов; существующую Data не очищайте — там остаются база, аккаунты, объявления и сборки.

Переменные backend:
AMVERA=1
STEAM_REQUIREMENTS_ENABLED=true
STEAM_WORKER_ENABLED=true
STEAM_WORKER_IDLE_SECONDS=10
STEAM_REQUEST_INTERVAL_SECONDS=4
STEAM_CATALOG_BACKFILL_ENABLED=false
STEAM_SEARCH_WAIT_SECONDS=18
DATABASE_URL=sqlite:////data/pc_upgrade.db
FRONTEND_URL=https://frontupgradelab-iwrawww.msk1.amvera.tech
BACKEND_URL=https://backupgradelab-iwrawww.msk1.amvera.tech
CORS_ORIGINS=https://frontupgradelab-iwrawww.msk1.amvera.tech
COOKIE_SECURE=true
COOKIE_SAMESITE=none
CATALOG_ADMIN_USER_IDS=<числовой ID аккаунта администратора>
REGARD_BOOTSTRAP_ON_START=true
REGARD_DOWNLOAD_ENABLED=true
REGARD_PRICE_URL=https://www.regard.ru/api/site/pricelist
REGARD_DAILY_SYNC_ENABLED=true
REGARD_DAILY_SYNC_INTERVAL_SECONDS=86400
STEAM_WORKER_ENABLED=true
OPENROUTER_SEARCH_ENABLED=false
OPENROUTER_ALLOW_PAID_WEB=false

`CATALOG_ADMIN_USER_IDS` — ID из `/api/auth/me`; несколько ID разделяются запятой. Без этой переменной панель загрузки прайсов недоступна. `CORS_ORIGINS` должен в точности совпадать с HTTPS-origin frontend. Steam worker запускается backend-процессом, отдельный проект для него не создавайте.

Оставьте существующие `SOURCE_PERMISSIONS` и подтверждения доступа Регарда без изменений. Если Data пустая, для разрешённого ежедневного импорта Регарда отдельно положите в `/data` файлы `price.xlsx`, `regard-schema.json` и `regard-rights.json`; права должны разрешать необходимое скачивание и публичный показ. Для существующей Data эти файлы и SQLite сохраняйте. Повторный SHA-256 обрабатывается идемпотентно.

Для e2e4 и KNS backend создаёт отсутствующие схемы и права в `/data/catalog-import/e2e4/` и `/data/catalog-import/kns/`. Откройте в профиле «Загрузка прайсов» и выберите магазин. Для e2e4 укажите XLSX или ZIP с одним XLSX. Для KNS укажите XLS или ZIP с одним XLS. KNS импортирует цены в RUB/RUR. Лимит загрузки для этих двух магазинов составляет 32 МиБ. Прайсы публикуются после проверки без рестарта.

Для CompDay и X-Com заранее разместите в Data backend-проекта `/data/catalog-import/<source>/schema.json` и `rights.json`. Затем загрузите прайс через ту же панель. Ежедневная загрузка действует для Регарда при наличии соответствующего разрешения. Проверьте каталог по `/api/catalog/categories` и через поиск.

SQL-поиск включается после создания проекции v2. Сначала проверьте на копии SQLite с реальными импортами. Для заполнения существующей базы выделите окно обслуживания и остановите импорты. Из корня backend выполните `python -m scripts.rebuild_offer_projection /data/pc_upgrade.db --backup /data/backups/pc_upgrade.before-search-v2.db`. Каталог backups должен существовать, файл резервной копии должен быть новым. Для возврата к прежнему поиску установите `OFFERS_SQL_PROJECTION_ENABLED=false` и перезапустите backend. `OFFERS_SEARCH_SLOW_MS=500` включает сводные замеры без поискового текста, города и идентификаторов пользователей. Значение 0 отключает запись.

BENCHMARK_REVIEWER_EMAILS: укажите email своих аккаунтов модераторов через запятую. Новые замеры pending до проверки. Очередь GET /api/benchmarks/submissions/review-queue; закрытый frametime GET /api/benchmarks/submissions/{id}/capture; решение PATCH /api/benchmarks/submissions/{id}. Распознавание файла не доказывает подлинность.

Steam: worker запускается backend автоматически, отдельный проект не требуется. Очередь и кеш используют ту же SQLite в /data; supervisor восстанавливает worker после падения. Новые SQLite используют DELETE/FULL; существующий WAL не конвертируется автоматически. Linux/container smoke на реальном хранилище ещё не выполнен: при необходимости запустите python -m scripts.steam_linux_smoke на отдельной временной БД.

После запуска проверьте /api/health, /api/catalog/readiness и /docs; затем авторизацию, общую ссылку, загрузку замера и подбор ПК с настоящего frontend origin. Целевой FPS основан на некалиброванной модели; вариант с доплатой показан отдельно. Docker и работа на Amvera из текущей среды не проверялись; deployment не выполнялся.
"""
FRONTEND_GUIDE="""# Frontend Amvera — текущий релиз

Распакуйте содержимое этого ZIP прямо в корень Code frontend-проекта (не в дополнительную вложенную папку). Среда Node.JS Browser; используйте `amvera.yml` из архива. Он задаёт `VITE_API_BASE_URL` для Vite во время production-сборки; runtime-переменная frontend в панели Amvera не нужна.

Backend: https://backupgradelab-iwrawww.msk1.amvera.tech
Frontend: https://frontupgradelab-iwrawww.msk1.amvera.tech

Сначала обновите backend из парного ZIP. Общие снимки сборок и импорт CSV/JSON используют его новые API. Создание снимка требует входа, чтение публичной ссылки — нет. Для объявления копируется прямая ссылка. Для обоих проектов содержимое ZIP размещается непосредственно в Code, без дополнительной внешней папки. Deployment не выполнялся.
"""

def files(kind):
    base=ROOT/kind
    roots={'app','scripts'} if kind=='backend' else {'src','public','scripts'}
    singles=BACKEND_FILES if kind=='backend' else FRONTEND_FILES
    for p in sorted(base.rglob('*')):
        rel=p.relative_to(base)
        if not p.is_file() or p.is_symlink():continue
        if rel.parts[0] not in roots and not (len(rel.parts)==1 and p.name in singles):continue
        if any(part in SKIP for part in rel.parts[:-1]):continue
        if p.name.startswith('.env') or p.suffix.lower() in EXT or p.name.endswith(('-wal','-shm','.test.js')):continue
        if kind=='backend' and rel.parts[0]=='scripts' and p.suffix!='.py':continue
        yield p,rel.as_posix()

def package(output):
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=True)
    manifest=[]
    for kind in ('backend','frontend'):
        target=output/f'UpgradeLab-{kind.capitalize()}-Amvera-ready.zip'
        entries=list(files(kind))
        with ZipFile(target,'w',ZIP_DEFLATED,compresslevel=7) as z:
            for p,rel in entries:z.write(p,rel)
            z.writestr('AMVERA_SETUP.md',BACKEND_GUIDE if kind=='backend' else FRONTEND_GUIDE)
        with ZipFile(target) as z:
            names=z.namelist()
            assert len(names)==len(set(names))
            assert z.testzip() is None
            required=BACKEND_FILES if kind=='backend' else FRONTEND_FILES
            assert required.issubset(names),(kind,'missing root files')
            if kind=='backend':
                for n in ('app/api/shared_builds.py','app/services/benchmark_capture.py','app/services/target_selection.py','scripts/startup.py','app/services/steam_lifecycle.py','app/services/steam_http.py','app/services/steam_storage.py','app/services/steam_parser.py','app/api/steam_requirements.py','app/workers/steam_requirements_worker.py','app/data/steam_game_index.json','scripts/steam_linux_smoke.py'):assert n in names
            for n in names:
                p=Path(n)
                assert not p.is_absolute() and '..' not in p.parts
                assert p.suffix.lower() not in EXT and not p.name.startswith('.env')
                assert not any(part in SKIP for part in p.parts[:-1])
                if kind=='backend':assert 'frontend' not in p.parts
                if p.suffix.lower() in ('.py','.js','.jsx','.json','.md','.yml','.txt'):
                    data=z.read(n)
                    if re.search(rb'sk-or-v1-[a-zA-Z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN (?:RSA |EC )?PRIVATE KEY-----',data):
                        raise RuntimeError('Possible secret in '+n)
        manifest.append({'archive':target.name,'files':len(names),'bytes':target.stat().st_size,'sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'nested_archives':0})
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(manifest,indent=2))
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',default=str(ROOT/'.artifacts/amvera-release'));args=parser.parse_args();package(args.output)
