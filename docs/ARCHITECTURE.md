# Архитектура UpgradeLab

Обновлено: 26.11.2026. Это краткая карта текущего устройства. Подробные исторические решения, протоколы и итерационные отчёты сохранены в `docs/` и перечислены в конце.

## Компоненты

- **Frontend:** React 18, Vite 6, обычный JavaScript. Страницы и UI расположены в `frontend/src`; HTTP-клиенты — в `frontend/src/api`, общая логика — в `frontend/src/lib` и `frontend/src/hooks`.
- **Backend:** FastAPI, Pydantic 2, SQLAlchemy 2 и SQLite. Точка приложения — `backend/app/main.py`; маршруты — `backend/app/api`; предметная логика — `backend/app/services`; схемы, конфигурация и модели — `backend/app/schemas`, `backend/app/core`, `backend/app/db`.
- **Поставка:** корневые `Dockerfile` и `amvera.yml` задают Docker-вариант. `frontend/amvera.yml` задаёт отдельную сборку frontend. Это два способа поставки, а не общая SQLite между двумя приложениями.

## Основные потоки

1. Frontend отправляет `/api/*` запросы. В dev-среде Vite проксирует их на backend; в публикации используется собранный публичный `VITE_API_BASE_URL`.
2. FastAPI применяет CORS и cookie-настройки из конфигурации, создаёт таблицы и выполняет аддитивные совместимые миграции. Локальная база по умолчанию находится в `backend/pc_upgrade.db`; production-контейнер требует SQLite под постоянным `/data`.
3. Поиск предложений проходит через API и `services/offers.py`, который использует SQLAlchemy и поисковую проекцию. Импорт прайса, права источников, доступность и публичный показ — отдельные проверки; наличие строки в прайсе не подтверждает наличие товара или разрешение на публикацию.
4. Сборка и апгрейд используют сервисы подбора, совместимости, цены и FPS. Steam Requirements имеет отдельное постоянное хранилище и управляемый worker; работа worker не должна переносить сетевой парсинг в UI.
5. Пользовательские аккаунты, сохранённые сборки/расчёты, объявления и бенчмарки обслуживаются своими API и сохраняются на backend.

## Важные границы достоверности

- FPS — оценка выбранной модели и доступных источников, не измерение на компьютере пользователя. Доступность прогноза не означает одинаковую точность для всех игр и разрешений. Не выводите отсутствующее измерение как реальное.
- Цена из прайс-листа — наблюдение на дату источника. Она сама по себе не подтверждает текущую цену, остаток, доставку или право на публичное использование каталога.
- Hardware-каталог и пользовательский ввод могут содержать неполные свойства. Неизвестная совместимость (BIOS, высота кулера, размеры корпуса, разъёмы БП) не должна превращаться в подтверждённую.
- Синтетические benchmark-оценки CPU/GPU — признаки для ранжирования, не эквивалент FPS.

## Эксплуатация

- На Amvera Docker-entrypoint `python -m scripts.startup` проверяет `/data` и запускает **один** Uvicorn worker на порту 80. Он отдельно стартует Steam supervisor и фоновые импорты согласно настройкам.
- Для раздельной публикации backend использует `/data` и CORS с точным HTTPS-origin frontend. Frontend собирается с публичным `VITE_API_BASE_URL`. Не размещайте локальную базу в frontend-проекте и не рассчитывайте на общий том между Amvera-проектами.
- Сетевые импорты, браузерные адаптеры и автоматическая загрузка источников подчиняются конфигурации и правам. Наличие флага само по себе не подтверждает разрешение магазина.
- Перед миграциями production нужен backup SQLite и проверка на копии. Текущая задача не выполняет миграций или deployment.

## Карта технической документации

- Входные требования и решения: `REQUIREMENTS.md`, `DECISIONS.md`.
- Результаты подбора: `BUILD_QUALITY_IMPROVEMENT_REPORT.md`, `BUILD_QUALITY_MATRIX_2026-11-26.json`, `FINAL_OPTIMIZER_AUDIT.md`, `SMART_PC_BUILDER.md`.
- Поиск и нагрузка: `PERFORMANCE_AUDIT.md`, `amvera-search-diagnostics.md`.
- FPS и бенчмарки: `FPS_ENGINE_V2.md`, `FPS_ENGINE_V3_EVALUATION.md`, `FPS_ENGINE_V3_STATUS.md`, `FPS_BENCHMARK_DATA.md`, `BENCHMARK_AGGREGATION.md`.
- Источники и импорт: `SOURCE_READINESS.md`, `SOURCE_ARCHITECTURE_PLAN.md`, `PARSER_RESEARCH.md`, `PRICE_FEED_IMPORT.md`, `REGARD_DAILY_SYNC.md`, `STEAM_REQUIREMENTS.md`.
- Безопасность, хранение и интерфейс: `AUTH_SECURITY.md`, `SSRF_SECURITY.md`, `SAVED_PRICES.md`, `MOBILE_ADAPTATION.md`, `DESIGN_SYSTEM.md`.
- Развёртывание, аудит и история: `AMVERA_PRODUCTION_RELEASE.md`, `DEPLOYMENT_CHECKLIST.md`, `TECHNICAL_AUDIT.md`, `IMPLEMENTATION_REPORT.md`, `CHANGELOG_DEV.md`.
