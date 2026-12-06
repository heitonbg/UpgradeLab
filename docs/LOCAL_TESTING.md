# Локальные проверки UpgradeLab

Требуются Python, Node.js и npm. Для проверки API временно задайте `DATABASE_URL` на отдельный SQLite-файл и отключите сетевые интеграции. Конфигурация приведена в `backend/.env.testing.example`. Рабочая БД, файлы прав, ключи и реальные пользовательские данные для тестов не нужны.

## Backend

В `backend` с установленными зависимостями:

~~~powershell
python -m unittest discover -s tests -q
python tests/test_smoke.py
python tests/test_recovery_offers.py
~~~

Два сквозных модуля запускаются отдельно. Discovery пропускает их штатно. Для воспроизведения релиза используйте свежую установку `requirements.txt`; браузерные проверки требуют Playwright отдельно.

## Frontend

В `frontend`:

~~~powershell
npm ci
npm test
npm run build
~~~

Для браузерной проверки сборки нужен относительный API и доступный Chromium или Edge. Из корня:

~~~powershell
python tools/flow_ui_smoke.py frontend/dist --browser "<путь к Chromium или Edge>"
git diff --check
~~~

Smoke проверяет маршруты на нескольких ширинах и отправку форм с изолированными тестовыми ответами. Для проверки цены, авторизации, очереди и сохранений используйте локальный backend с одноразовой SQLite и явно подготовленными данными. Полная эксплуатационная проверка выделена в [руководстве по Amvera](AMVERA_PRODUCTION_RELEASE.md).
