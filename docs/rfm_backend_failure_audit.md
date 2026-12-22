# Аудит четырёх ошибок backend после синхронизации с main

Ветка `feat/rfm-production-hardening`. Контрольные точки:
`3c79b29f4e77f5c3686f8e614aa3ee3ef31e2109` и
`7f66454a5edb5d2f606e7240dca9a28ee8fd1311`.

## Воспроизведение и причины

До изменений те же четыре node ID запущены с `-vv --tb=long` на обеих версиях.
Для исходной версии использован отдельный локальный clone с detached HEAD.
Оба прогона использовали один Python и изолированные схемы локального PostgreSQL.
Для воспроизведения ошибки подготовки `CALLTRACK_ROOT` указывал на отсутствующий
путь. На `3c79b29` результат **3 failed, 1 error за 5,69 с**, на `7f66454` —
**3 failed, 1 error за 4,42 с**.

| Тест | Причина | Исторический/новый | Связь с RFM | Статус |
|---|---|---|---|---|
| `backend/tests/test_snapshot_full_fill_lab.py::test_runner_control_flow_with_fake_docker_only[160016-0]` | Runner завершился с кодом 1 до Docker. Входной Git guard отклонил дерево приложения, отличающееся от кандидата `33ed69c`. | Есть на обеих версиях | Нет. Harness измеряет наполнение снимка сезонности. Production backend к этому shell runner не обращается. | Фикстура запускает тот же runner в отдельном checkout закреплённого кандидата. |
| `backend/tests/test_snapshot_full_fill_lab.py::test_runner_control_flow_with_fake_docker_only[160015-1]` | Тот же ранний отказ. Внешний код 1 совпал с ожидаемой проверкой версии PostgreSQL, но fake Docker так и не запустился и журнал вызовов не появился. | Есть на обеих версиях | Нет. Лабораторный control flow. | Та же фикстура доводит выполнение до проверки версии и сохраняет исходные assertions. |
| `backend/tests/test_updater_schema28.py::test_native_migration28_protected_settings_defaults_and_old_models` | Исторический job `safety` ожидает launcher схемы 28 с закреплённой SHA256, а тест ему передавал текущий launcher схемы 31. Отказ происходит до выполнения миграции. | Есть на обеих версиях | Общий файл launcher используется двумя задачами, но ошибка относится к несовместимому тестовому входу для перехода 27 → 28. Проверяемый релиз RFM использует 29 → 30 → 31. | Фикстура передаёт исторический backend с нужным launcher и графом миграций. Исторический updater и его pins сохранены. |
| `backend/tests/test_calltrack_dashboard_contract.py::test_http_contract_actual_router_and_sql` | Fixture `contract` не нашла `api/dashboard_sales.php` во внешнем checkout. HTTP/SQL-часть не началась. | Есть на обеих версиях | Нет. Проверяется контракт Calltrack → Sales Journal для dashboard-sales. | С реальным checkout Calltrack на `d9fab22ed9d5ab95ce71879d20f823925bf9ec63` HTTP/SQL-тест прошёл. |

Существенные кадры traceback до исправления. Полные исходные traceback сохранены
в `/workspace/rfm-backend-audit/baseline-reproduce.log` и
`/workspace/rfm-backend-audit/merged-reproduce.log`.

```text
[160016-0] backend/tests/test_snapshot_full_fill_lab.py:256
    assert result.returncode == expected, result.stdout + result.stderr
E   AssertionError
E   assert 1 == 0

[160015-1] backend/tests/test_snapshot_full_fill_lab.py:257
    calls = [json.loads(line) for line in journal.read_text().splitlines()]
    pathlib.py:1027 → self.open(...)
E   FileNotFoundError: [Errno 2] No such file or directory: '.../calls.jsonl'

backend/tests/test_updater_schema28.py:212
    assert before.returncode == 0, before.stderr
E   AssertionError: DEPLOY_SCHEMA_JOB_FAILED
E   assert 1 == 0

backend/tests/test_calltrack_dashboard_contract.py:26, fixture contract
    assert (root / "api/dashboard_sales.php").exists(), "Set CALLTRACK_ROOT to the Calltrack checkout"
E   AssertionError: Set CALLTRACK_ROOT to the Calltrack checkout
```

Команда Git guard из `tools/run_snapshot_fill_lab.sh:14` отдельно вернула 1 в обоих
checkout. В updater27 payload, который адаптирует updater28, проверка байтов
launcher стоит до `runpy.run_path` и подключения к PostgreSQL. Хеш текущего
launcher на обоих SHA — `1014848530d269583fae79de9dab29bff8c1771c2bbedbadc0e188a78626c6b0`.
Ожидаемый updater28 хеш
`1281639978dfc816c17e3be5d2c16e11c0d5153c4549f633ff4306f47f7260f0`
совпадает с байтами из `2b92569e9b8af53c3c13f38a7621181797a4e90f`.
Lab guard и updater отказали в неподходящем контексте, как и предусмотрено.

## Минимальные изменения

- Lab-тест использует временный checkout кандидата из локальной истории Git.
  Текущие worker и summarizer добавляются в дерево вне путей, проверяемых guard.
  Оба параметра по-прежнему проверяют настоящий shell runner, mock Docker и
  прежние ожидаемые коды выхода.
- Интеграционный тест updater28 запускает payload с архивом исторического
  backend. Проверка фикстуры подтверждает исходный SHA256, а subprocess видит
  соответствующие модели и миграции до 28. Изменять сам updater28 не требуется.
- Для Calltrack минимальное изменение окружения — отдельный checkout и явный
  `CALLTRACK_ROOT`. Ревизия `72e0265` из workflow проверяет другой контракт
  (историю) и не содержит ожидаемый вызов с `+$period`. На ней зафиксирован
  отдельный отказ на строке 29 `Calltrack dashboard upstream call changed`.
  Ревизия `d9fab22` содержит контракт периода и прошла на обеих версиях Sales
  Journal. Тест сохраняет явную ошибку, если checkout отсутствует или несовместим.

В CI следует подготавливать обе исторические ревизии Sales Journal (достаточная
глубина истории) и checkout Calltrack по совместимому SHA. Для локального запуска:

```sh
git clone https://github.com/kasherehauwa01-sudo/Calltrack.git /path/to/Calltrack
git -C /path/to/Calltrack checkout --detach d9fab22ed9d5ab95ce71879d20f823925bf9ec63
CALLTRACK_ROOT=/path/to/Calltrack PYTHONPATH=backend python -m pytest \
  backend/tests/test_calltrack_dashboard_contract.py
```

## Изоляция изменений RFM

Сравнение `3c79b29..7f66454` не выявило изменений RFM coalescing, retention,
background worker, атомарной публикации, блокировок и защиты активного снимка,
миграций 29–31, startup или launcher. Из кода сервисов main изменил формат почтового
вложения HoReCa, а из router — HoReCa и динамику продаж. Manifest был обновлён
при синхронизации и повторно проверен на 195 файлах. Текущие правки относятся
к двум тестовым файлам и отчёту, поэтому manifest остался применим с SHA256
`b738999d87878d23750cf9b3653e01e79dc95fef0f7a16c50cb913865c95837a`.
Проверки на локальной PostgreSQL охватывают последовательные импорты, отмену и
повтор пакета, конкуренцию cleanup с публикацией, защиту активного снимка,
сохранение ошибки и backoff, раздельный статус health и запрет downgrade 31 при
незавершённой очистке.

## Повторное тестирование

| Набор | Прошли | Пропущены |
|---|---:|---:|
| RFM coalescing, hardening, retention и snapshots | 40 | 0 |
| Schema release | 7 | 0 |
| Background maintenance | 8 | 0 |
| Startup, migrations и исторические updater | 46 | 256 |
| Динамика продаж, общие фильтры и HoReCa | 40 | 0 |
| Snapshot lab | 9 | 1 |
| Контракт Calltrack | 1 | 0 |
| **Расширенный прогон** | **151** | **257** |

Расширенный прогон завершился без падений и ошибок за 214,66 с. Предыдущий
расширенный прогон дал 140 passed, 256 skipped, 1 failed. Разница — исправление
updater28 и добавление файла Snapshot lab и контракта Calltrack к составу прогона.
Пропуски зависят от явно запрашиваемых исторических updater-артефактов,
локальных opt-in и отдельной синтетической базы нагрузочного smoke-теста.

Полный backend: **1206 passed, 360 skipped, 0 failed, 0 setup errors**,
865,68 с. Осталось одно предупреждение Starlette о deprecated alias anyio.
На `7f66454` до исправлений: 1202 passed, 360 skipped, 3 failed, 1 setup error.
На контрольном прогоне до синхронизации: 1189 passed, 364 skipped, 7 failed,
1 setup error. В сравнении с последним прогоном после синхронизации все четыре
прежде неуспешных теста прошли, а число пропусков осталось тем же.

Ruff 0.17.8: 1668 замечаний до и после изменений. Множество диагностик по файлу,
коду и сообщению совпадает с учётом кратности. `git diff --check` прошёл.
Проверенные команды и журналы находятся в `/workspace/rfm-backend-audit`.

Повторный целевой прогон перед публикацией: **91 passed, 4 skipped** за 179,85 с.
В него вошли четыре сценария аудита, RFM, schema release, фоновые задачи и
проверки startup. Четыре Compose-проверки пропущены по штатному условию opt-in.
В журнале mock Docker видны два запроса версии и два запуска fill для 16.16,
один запрос версии и ни одного запуска fill для 16.15.

## Готовность к PR и production

PR можно открывать после включения в него двух исправлений фикстур и этого
отчёта. Полный backend прошёл с документированным окружением. Изменений
production-кода и оснований менять алгоритм RFM, миграции или launcher нет.
Исходный HEAD правок для PR — `7f66454`.

Результат fake Docker проверяет последовательность команд, но не измеряет
производительность реального lab-кандидата. Контракт Calltrack проверен на
закреплённой ревизии, поэтому CI и production-сверка должны учитывать фактически
используемую версию. Перед production сохраняются условия RFM Hardening:
репетиция 29 → 30 → 31 и отката на сопоставимой копии, восстановление из
backup/PITR, контроль WAL, свободного диска и реплик, остановка backend и writers
на время перехода и проверка `/api/health/rfm` после запуска.
Все проверки этого аудита использовали локальное окружение и синтетические данные.
