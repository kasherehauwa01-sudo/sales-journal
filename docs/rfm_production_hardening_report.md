# RFM production hardening

Дата: 21 декабря 2026. Ветка: `feat/rfm-production-hardening`.
Основание: `b83b0b4a300ce758f897378d9c3ae371c1ed734b`, реализация RFM
`06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a`.

## Вердикт

**READY WITH CONDITIONS** для контролируемого внедрения. Исправлены монолитная
очистка, потеря видимости ошибки cleanup и отсутствие проверенного перехода
launcher. Production, его данные, образы, архивы и резервные копии не затрагивались.
Main не изменялся, merge и deployment не выполнялись.

Лабораторные проверки не доказывают достаточность ресурсов production на 19 ГБ.
Перед выпуском обязательны репетиция на сопоставимой копии, проверенный backup/PITR,
свободное место для WAL, контроль долгих транзакций/репликации и исключительное окно
остановки всех backend/writers. Это условия допуска, а не уже выполненные действия.

## Изменения C1: порционная очистка

Код: [rfm_retention.py](../backend/app/services/rfm_retention.py),
[rfm_snapshot.py](../backend/app/services/rfm_snapshot.py),
[models/rfm.py](../backend/app/models/rfm.py).

Каждый пакет получает существующий `RFM_LOCK=734190222`, блокирует singleton
активного указателя `FOR UPDATE`, заново вычисляет активный снимок и три последних
неактивных **полных** поколения. Устаревшему поколению ставится необратимый
`retiring_at`. Клиенты удаляются по составному PK `(snapshot_id, client_key)` с
`ORDER BY client_key LIMIT N`. `DELETE ... RETURNING` возвращает не более N ключей:
список всех исторических клиентов в RAM не загружается.

Удаление дополнительно исключает активный ID. Заголовок удаляется только после
проверки отсутствия клиентов; FK CASCADE сохранён, но штатный CASCADE уже пустой.
FK активного указателя остаётся RESTRICT. Триггеры схемы 31 запрещают назначать
частично удалённое поколение активным, помечать активное поколение на удаление и
снимать метку начатого удаления. Первичные ключи и источники sales/sale_items не
меняются. R/F/M, сегментация и алгоритм построения не изменены.

Каждый пакет — отдельная транзакция. Между пакетами соединение, транзакция и
advisory lock освобождены. Сохраняемый deadline согласует темп разных процессов.
Cleanup не берёт SOURCE_LOCK; порядок публикации RFM→SOURCE остаётся прежним.
Общий RFM_LOCK сериализует пакет с публикацией; try-lock позволяет другому worker
вернуться busy. Публикация больше не вызывает очистку синхронно: после commit
записывается durable intent и посылается только сигнал отдельному worker.

Во время первоначального backlog снимков может быть больше четырёх. После его
обработки остаются активный и три предыдущих полных поколения. Неполные поколения
никогда не возвращаются в тройку сохраняемой истории. Выбор производится снова
в каждом пакете, включая после параллельной публикации.

SAVEPOINT ограничивает удаление. Обычная SQL-ошибка откатывает пакет, после чего
ошибка/backoff фиксируются во внешней транзакции **до освобождения RFM_LOCK**.
Отмена задачи либо разрыв соединения откатывают текущую транзакцию; уже завершённые
пакеты не теряются. При недоступной БД записать ошибку в эту БД невозможно: worker
логирует инфраструктурную ошибку, health возвращает unavailable, durable intent
остаётся для следующего запуска. Если чтение БД работает, но worker не может
сохранить ошибку (например, запрет записи), health также учитывает локальную
ошибку worker: `cleanup_worker_error`, HTTP 503. Durable counters не выдумываются.
Этот инфраструктурный сигнал хранится в памяти процесса, в отличие от штатных
SQL-ошибок внутри SAVEPOINT; при полном отсутствии возможности записи сохранить
его через restart невозможно. После завершения cleanup другим процессом устаревшая
локальная ошибка больше не ухудшает health.
Никакая ошибка очистки не откатывает публикацию.

## C2: сохраняемое состояние и мониторинг

В `rfm_refresh_state` добавлены `cleanup_last_error`, `cleanup_last_attempt_at`,
`cleanup_next_attempt_at`, `cleanup_last_success_at`, `cleanup_failures`,
`cleanup_batches`, `cleanup_deleted_clients`, `cleanup_deleted_snapshots`.
Сохраняется SQLSTATE либо имя класса исключения, без текста SQL/клиентских данных
в штатном сообщении о неудачном пакете. Last success — время последнего успешного
пакета, а не обязательно завершения всего backlog. Счётчики накопительные.

Backoff: 60, 120, 240… секунд, максимум 3600; deadline определяется временем БД.
Проверка до deadline не увеличивает число попыток. Первый успешный пакет сбрасывает
ошибку/failure_count; остаток очереди продолжает иметь cleanup_status=pending.
Перезапуск backend не сбрасывает ошибку или deadline. Worker может выполнить попытку
позже deadline из-за poll/backoff планировщика, но не раньше него.

`refresh_status` и результат refresh_tick разделяют `publication_status` и
`cleanup_status`. Publication current не скрывает cleanup error; periodic помечает
такой результат degraded с error_code. Новый `GET /api/health/rfm` возвращает
эти поля и детали cleanup, HTTP 503 при ошибке очистки, отсутствии снимка или
недоступности БД. Publication pending при существующем снимке не считается падением
доступности: на длительный pending нужен отдельный alert. Старый `/api/health`
по-прежнему возвращает `{"status":"ok"}`; он **не является проверкой retention**.
Существующие отчёты и их JSON-ответы не менялись; новый endpoint аддитивный.

Worker зарегистрирован один раз в TaskGroup lifespan. Cleanup имеет начальную
задержку poll_seconds: startup сам не удаляет историю. Без ранее зафиксированного
cleanup_pending очистка ничего не делает. Уже начатый backlog после рестарта
продолжается фоновым worker. Shutdown отменяет/дожидается worker; текущий пакет
откатывается. Импорт по-прежнему будит refresh_tick, durable debounce и проверки
под SOURCE_LOCK обеспечивают повторный расчёт после стабильного источника.

| Переменная окружения | По умолчанию | Назначение |
|---|---:|---|
| `RFM_CLEANUP_BATCH_SIZE` | 1000 | 1–10000 удаляемых клиентов в одной транзакции |
| `RFM_CLEANUP_BATCH_DELAY_SECONDS` | 0.25 | Пауза без lock/connection; общий deadline в БД |
| `RFM_CLEANUP_MAX_BATCHES_PER_TICK` | 20 | Верхняя граница пакетов за проход |
| `RFM_CLEANUP_BUDGET_SECONDS` | 5 | Проверяется между пакетами, не жёсткий timeout транзакции |
| `RFM_CLEANUP_POLL_SECONDS` | 5 | Интервал фонового worker и начальная задержка |
| `RFM_CLEANUP_STATEMENT_TIMEOUT_SECONDS` | 15 | Timeout отдельного SQL; lock_timeout=1s |
| `RFM_CLEANUP_BACKOFF_SECONDS` | 60 | Начальный backoff |
| `RFM_CLEANUP_BACKOFF_MAX_SECONDS` | 3600 | Максимальный backoff |

Успех логируется только после commit: снимки до/после, фактически удалённые клиенты
и заголовки, размер relation до/после, duration_ms и lock_held_ms. Размер берётся
через pg_total_relation_size, без COUNT по миллионам клиентов. SQL определения
необходимости пересчёта источника не менялся и не сканирует sales целиком.

## C3: схема, launcher и проверяемый выпуск

Новая миграция: [20261217_31_rfm_retention_hardening.py](../backend/alembic/versions/20261217_31_rfm_retention_hardening.py).
Цепочка **29 → 30 → 31**. Опубликованные миграции 29 и 30 побайтно не изменены.
Миграция 31 добавляет поля и защитные функции/триггеры только в метаданных RFM;
она не изменяет огромную таблицу клиентов, не выполняет backfill/UPDATE/DELETE
существующих данных и не меняет источники аналитики. DDL транзакционный.
Повторный `alembic upgrade head` не выполняет миграцию повторно.

Launcher новой версии ожидает 31 и проверяет поля и включённые триггеры. Обычный
запуск на старой схеме запрещён; старый launcher не начинает поддерживать 30/31.
Новый runtime держит shared SCHEMA_LOCK на всём lifespan, schema job требует
exclusive lock. Старые checksum-guarded updater29/28 не модифицированы.

[tools/rfm_schema_release.py](../tools/rfm_schema_release.py) — отдельная явная
операция перехода, не deploy и не автозапуск приложения. Перед подключением
проверяет SHA256 manifest, инвентарь файлов, контрольные суммы приложения,
Alembic config/scripts, миграций и launcher. Код launcher/ORM/config импортируется
только после проверки manifest; отказ при неверной checksum до импорта подставного
launcher проверяется отдельным subprocess-тестом. Сам bootstrap и Python-окружение
должны быть доверенными (проверенный commit/image), это не sandbox недоверенного кода.
Digest manifest должен поступать из
доверенного review/release, а не вычисляться из непроверенного скачанного архива
в момент применения. Для rollback проверяется замороженный пакет прежнего
schema29-приложения `7feafc3`.

Tool требует явные Compose project/service, непустой инвентарь остановленных
контейнеров и отсутствие других подключений к этой БД. Затем берёт session locks
схемы, RFM, источников/импорта и проверяет schema preflight до/после каждого шага.
Проверка инвентаря повторяется. Новая версия применяет 30, затем 31, каждую в своей
транзакции. При прерывании после 30 версия остаётся 30; новый явный запуск продолжает
с неё. При ошибке внутри DDL 31 транзакция откатывается. Никакого автоматического
downgrade после ошибки нет. Timeout DDL: lock 2s, отдельный statement 30s.

Manifest данного релиза: `deploy/rfm_hardening_manifest.json`, SHA256
`ae94a302ae92285d5f06ddf39457617affdb1f2e872fdaec25b628756afd98ae`.
Проверен локально до публикации; история updater28/29 и их pins не переписаны.

**Граница гарантии:** старые backend не владеют runtime SCHEMA_LOCK. Ни проверка
Docker, ни pg_stat_activity не являются запретом для внешнего оператора/оркестратора
запустить старый процесс между проверками. Поэтому остановка всех экземпляров,
внешних jobs и отключение restart/auto-deploy на всё окно обязательны. Tool
отказывается работать при обнаруженных live clients; неизвестные Compose-проекты
или другие хосты должны быть инвентаризированы оператором. Это не rolling upgrade.

## Фактически выполненные проверки

Использованы только локальные одноразовые PostgreSQL-базы: `rfm_test`,
`import_control_test`, `analytics_shadow_test`. Рабочий production DATABASE_URL
не использовался как тестовый источник. Незавершённые запуски не учитываются.

| Запуск | Фактический результат |
|---|---|
| RFM + background + launcher/migrations: 8 файлов ниже | **89 passed, 51 skipped**, 260.38 s |
| Compose config для исторических migration/rollback templates (отдельный opt-in) | **4 passed**, 3.89 s |
| Frontend `npm test` | **164 passed**, 18 файлов, 105.34 s |
| Полный backend `pytest backend/tests -q --tb=short -rs` | **1189 passed, 364 skipped, 7 failed, 1 setup error**, 951.59 s |

Целевой набор запускается с тремя явно заданными локальными URL
`RFM_TEST_DATABASE_URL`, `IMPORT_CONTROL_TEST_DATABASE_URL`,
`SCHEMA25_TEST_DATABASE_URL` (соответственно перечисленным БД; driver asyncpg):

```sh
PYTHONPATH=backend .venv/bin/python -m pytest \
  backend/tests/test_rfm.py backend/tests/test_rfm_snapshot.py \
  backend/tests/test_rfm_retention.py backend/tests/test_rfm_hardening.py \
  backend/tests/test_rfm_schema_release.py backend/tests/test_background_maintenance.py \
  backend/tests/test_schema25_startup.py backend/tests/test_updater_schema29.py \
  -q --tb=short -rs
```

**51 skip в целевом наборе:** 47 требуют отсутствующего внешнего, проверенного
updater26-артефакта. Ещё 4 Compose-проверки прошли при отдельном opt-in. Новые RFM/retention,
schema31 и release tests не пропущены. Исторический тест schema26 актуализирован:
новый default31 обязан отказать на26, старый check/rollback требует явного
`--expected-revision`; проверка версии не ослаблена.

Дополнительно выполнен реальный Docker inventory probe: создан отдельный
локальный контейнер с тестовыми Compose labels, проверено принятие stopped,
отказ running и повторное принятие после stop. Контейнер выполнял `sleep`:
это проверка Docker-состояний, не запуск production-образа. Он оставлен
остановленным; образ и данные существующих контейнеров не удалялись.
Проверки live DB clients и shared SCHEMA_LOCK выполнялись на реальной PostgreSQL.
Старое приложение `7feafc3` реально отвечало по HTTP после downgrade, но запускалось
из проверенного архива в тестовом Python-окружении. Полный production Compose/image
rollout остаётся обязательной отдельной репетицией перед внедрением.

В полном backend имеются известные сбои вне RFM:

- Четыре теста динамики продаж: `NameError: article` в неизменённом
  `backend/app/routers/sales_dynamics_report.py`.
- `test_updater_schema28.py::test_native_migration28_protected_settings_defaults_and_old_models`:
  старый updater28 закрепляет исторический checksum, а тест передаёт текущий launcher.
  Pin не ослаблялся ради зелёного теста.
- Два параметра `test_snapshot_full_fill_lab.py::test_runner_control_flow_with_fake_docker_only`:
  лабораторный runner проверяет исходники относительно фиксированного `33ed69c`;
  уже исходный `b83b0b4` ему не соответствует.
- `test_calltrack_dashboard_contract.py::test_http_contract_actual_router_and_sql`:
  отсутствует внешний checkout `/workspace/Calltrack` (setup error).

Первые пять падений **повторно выполнены на архиве исходного b83b0b4** в локальной
PostgreSQL: `5 failed in 4.90s`, те же причины. Для двух lab-тестов отдельно
подтверждены неизменность runner/tests и ненулевой
`git diff --quiet 33ed69c b83b0b4 -- backend/app backend/alembic backend/start_backend.py`:
это ровно ранний guard runner до вызовов fake Docker. Не выдаём эту проверку Git
за отдельный успешный запуск lab suite. Полный backend не объявляется зелёным;
эти исходные дефекты/внешние зависимости требуют отдельного решения команды.

Дополнительные health/checksum-проверки включены в итоговый целевой набор после
старта полного backend-прогона. Его исходные количества не пересчитывались задним
числом. Финальные health- и bootstrap-ветки проверены целевым набором. `git diff --check`, manifest
и побайтная неизменность опубликованных миграций 29/30 проверены отдельно.

### Связь требований с реализацией и тестами

| Проверка | Реализация | Проверка в PostgreSQL |
|---|---|---|
| Ограниченный DELETE, active + 3, продолжение | [cleanup_batch](../backend/app/services/rfm_retention.py#L91) | `test_batches_mark_partial_preserve_four_and_forbid_reactivation`, `test_fresh_backend_process_resumes_committed_partial_retirement` |
| Частичное поколение, FK и запрет активации | [миграция 31](../backend/alembic/versions/20261217_31_rfm_retention_hardening.py#L10) | Проверки SQLSTATE 23514, запрета downgrade при retiring_at |
| Конкурентный cleaner и publication | [RFM_LOCK](../backend/app/services/rfm_retention.py#L108) | `test_publication_and_second_cleaner_wait_for_only_one_batch`, отдельные процессы из `test_rfm_retention.py` |
| Ошибка после DELETE, backoff, timeout | [SAVEPOINT и ошибка](../backend/app/services/rfm_retention.py#L137) | `test_sql_error_rollback_backoff_doubles_and_success_clears`, `test_statement_timeout_persists_error_and_rolls_back_batch` |
| Раздельные статусы и health | [health](../backend/app/main.py#L56), [periodic](../backend/app/services/background_workers.py#L15) | `test_health_additive_contract_and_worker_degraded_status` |
| Lifecycle и запрет schema job при live runtime | [lifespan](../backend/app/main.py#L15) | `test_lifespan_holds_runtime_lock_and_awaits_worker_shutdown`, live-client/shared-lock release tests |
| Upgrade/downgrade и прерванный DDL | [release tool](../tools/rfm_schema_release.py), [launcher](../backend/start_backend.py#L466) | `test_release_upgrade_interruption_resume_and_reviewed_rollback`, `test_failed_migration31_rolls_back_ddl_and_retries` |

Тесты находятся в [test_rfm_hardening.py](../backend/tests/test_rfm_hardening.py),
[test_rfm_schema_release.py](../backend/tests/test_rfm_schema_release.py),
[test_rfm_retention.py](../backend/tests/test_rfm_retention.py),
[test_background_maintenance.py](../backend/tests/test_background_maintenance.py).
Дополнительная проверка health при невозможности сохранить ошибку:
`test_health_exposes_worker_error_when_database_cannot_record_it`.
Поиск потребителей снимков в `backend/app` подтвердил чтение через active pointer;
API истории поколений или внешних ссылок на удаляемые поколения в приложении нет.
Внешние ad-hoc SQL-потребители production в этой среде недоступны и не проверялись.

## Нагрузочные испытания на реальной PostgreSQL

Скрипт: [benchmark_rfm_retention.py](../backend/scripts/benchmark_rfm_retention.py).
Сырые числа, окружение и EXPLAIN: [rfm_hardening_benchmark_results.json](rfm_hardening_benchmark_results.json).
PostgreSQL 16.15, локальный Docker, синтетические данные. Каждый случай — новая
пустая БД; два устаревших поколения плюс четыре сохраняемых по 47 500 клиентов.
В итоге во всех случаях остаются **4 снимка / 190 000 клиентских строк**.
Размер строки с индексом около 715 байт; metrics содержит синтетический payload.
Batch=1000, пауза=.25s. Измерена очистка, не время подготовки данных.

| Удалено клиентов | Время, с | WAL, МБ | Python peak RSS, МБ | PostgreSQL sampled RSS, МБ | Lock max / p95, мс | Коммиты |
|---:|---:|---:|---:|---:|---:|---:|
| 50,000 | 17.567 | 3.215 | 64.369 | 157.663 | 359.902 / 192.976 | 50 |
| 250,000 | 80.168 | 166.163 | 64.373 | 158.036 | 294.965 / 128.980 | 250 |
| 500,000 | 180.445 | 384.058 | 64.770 | 158.110 | 942.692 / 177.471 | 500 |
| 1,000,000 | 369.149 | 771.010 | 65.401 | 217.162 | 1976.154 / 208.335 | 1000 |

МБ = 10⁶ байт. В каждом случае дополнительно отменена одна транзакция **после
выполненного DELETE**; её откат проверен по числу строк. Соединения закрывались
и создавались заново, затем удаление продолжалось. Реальный новый процесс отдельно
проверяется `test_fresh_backend_process_resumes_committed_partial_retirement`.
Время включает эти проверки и паузы. Запуски напрямую вызывают cleanup_batch:
дополнительные паузы фонового worker между проходами не моделировались, поэтому
это не обещание времени полного production backlog.

WAL — фактический `pg_wal_lsn_diff` всего лабораторного кластера за очистку, включая
отменённую транзакцию, full-page images и autovacuum (в том числе предыдущих
синтетических БД). Это не точное выделение WAL исключительно DELETE. Никаких
production-данных и других приложений в этом кластере нет. Тестовые suites на
других контейнерах использовали тот же Cloud host и могли конкурировать за I/O/CPU.
CPU quota среды: `200000/100000` (2 CPU), PostgreSQL container memory limit 1.5 GiB.

Python RSS — kernel lifetime peak отдельного процесса, включая подготовку данных.
PostgreSQL RSS — **наблюдаемый**, не строгий пик одного backend: чтение /proc с
паузой .25s плюс накладные расходы Docker. Включает отображённые shared buffers;
это не RAM всех процессов PostgreSQL. Отдельно kernel `memory.peak` всего контейнера
за все случаи = **1 610 616 832 байта**, включая file cache и подготовку данных.
Лимит памяти достигался (`memory.events max=13785`), `oom=0`, `oom_kill=0`.
Эти показатели нельзя складывать как точный одновременный пик RAM сервера.

Lock time — клиентский таймер после получения RFM_LOCK/установки application_name
до завершения commit; не серверная трассировка момента захвата каждого lock.
EXPLAIN на миллионном случае показывает LIMIT → Index Only Scan и поиск удаляемых
строк по `rfm_snapshot_clients_pkey`, без полного сканирования таблицы клиентов.
Один Seq Scan в плане относится к singleton `rfm_snapshot_state`.

Физический размер таблицы клиентов до/после очистки, байты:

| Сценарий | До | После |
|---:|---:|---:|
| 50,000 | 171,499,520 | 171,499,520 |
| 250,000 | 314,376,192 | 314,392,576 |
| 500,000 | 492,969,984 | 493,010,944 |
| 1,000,000 | 850,157,568 | 850,214,912 |

## PostgreSQL: место, WAL и блокировки

DELETE оставляет dead tuples до VACUUM. Обычный VACUUM освобождает место для
повторного использования внутри relation, обычно не возвращая 11 ГБ файловой
системе. Наши замеры не обещают уменьшения pg_total_relation_size. Автоматического
VACUUM FULL/REINDEX нет. Нормальный autovacuum следует оставить включённым и
наблюдать n_dead_tup, время vacuum, I/O и его отставание.

Долгие транзакции/старые snapshots, replication slots и отстающие replicas могут
удерживать xmin/WAL. Пакеты ограничивают одну транзакцию и время удержания
RFM_LOCK, но не общий WAL многомиллионной очистки. Full-page images/checkpoints
существенно меняют WAL на строку, поэтому линейная экстраполяция одного прогона
не является запасом диска для production. Архивирование, PITR и replicas должны
успевать принимать WAL; при недостаточном месте очистку нужно остановить
контролируемой остановкой worker/backend, сохранив intent, затем устранить причину.

Обычные SELECT отчётов не блокируются row deletes, но конкурируют за CPU/I/O/cache.
Публикация RFM ждёт не весь backlog, а текущий пакет. Максимальное время SQL 15s
не означает верхнюю границу 15s на всю транзакцию с несколькими SQL; budget 5s
мягкий. Внешний timeout, отменяющий всю cleanup-задачу, намеренно не используется:
SQL timeout обрабатывается внутри SAVEPOINT и сохраняет ошибку/backoff. Отмена
при shutdown остаётся отменой, а не неуспешной SQL-попыткой.
Измеренные лабораторные lock times не SLA production. Размер пакета можно
уменьшить, задержку/poll увеличить, не меняя математический алгоритм RFM.

REINDEX нужен только после измерения индексов/bloat и оценки пользы; для online
варианта учитывать дополнительный диск/WAL и ограничения CONCURRENTLY.
VACUUM FULL возможен только отдельным согласованным действием после оценки
ACCESS EXCLUSIVE блокировки, места для новой копии heap+индексов, WAL, backup и
длительности простоя. Настоящая работа не запускала ни VACUUM FULL, ни REINDEX.

## Безопасный план внедрения (оператором, не выполнен здесь)

1. Зафиксировать immutable release commit/image digest и доверенный SHA256
   `deploy/rfm_hardening_manifest.json`. Проверить неизменность старых пакетов,
   образы и сценарий восстановления backup/PITR на изолированной копии.
2. На сопоставимой копии прогнать первую очистку с реальными размерами строк,
   индексами и конкурентным чтением отчётов. Проверить запас места PostgreSQL,
   pg_wal, архивов, replicas/slots и отсутствие долгих транзакций. Не удалять
   резервные копии/образы ради освобождения места.
3. Остановить все backend, workers, импорты и внешние writers; отключить автоматический
   restart/deploy на время окна. Сохранить исходные Compose-проект, image IDs,
   конфигурацию и schema revision. Не запускать одновременно несовместимые версии.
4. В доверенном окружении нового релиза установить flags
   `ANALYTICS_SIGNALS_ENABLED=false`, `ANALYTICS_AUTOMATION_ENABLED=false`,
   `ANALYTICS_SIGNALS_MODE=SHADOW`; DATABASE_URL задаётся безопасно в окружении.
   Выполнить явный `tools/rfm_schema_release.py apply --action upgrade --project
   <project> --backend-service <service> --manifest deploy/rfm_hardening_manifest.json
   --manifest-sha256 <trusted-sha256>`. Это применит 29→30→31 (либо 30→31), проверит
   результат и оставит приложение остановленным.
5. Проверить новым launcher `--check-only --expected-revision 20261217_31`.
   Только после успешного preflight отдельно запустить проверенный новый image.
   Не использовать updater29 для схемы 31 и не обходить проверку ожидаемой версии.
6. Проверить `/api/health` и `/api/health/rfm`, отдельно publication/cleanup.
   Проверить реальный импорт и публикацию после периода стабильности. Начать с
   batch=1000/delay=.25 либо меньшего темпа, наблюдая lock duration, WAL, место,
   lag и ошибки. После опустошения backlog проверить активный + 3 предыдущих.
7. При проблеме остановить обработку, сохранить диагностику, восстановить ресурсы
   или перейти к явному rollback ниже. Не повторять ошибочный запуск без понимания
   причины и не подменять preflight руками.

## План отката

1. Остановить новые backend/jobs; исключить автоматические перезапуски. Зафиксировать
   active ID, revision, cleanup_status, ошибки, backups и исходный image.
2. Если есть `rfm_snapshots.retiring_at IS NOT NULL`, downgrade 31 **запрещён**.
   Под новой версией безопасно закончить начатые удаления ограниченными пакетами
   (`python -m scripts.rebuild_rfm_snapshot --cleanup`), учитывая backoff. CLI
   выполняет только ограниченный проход; повторять явно до отсутствия неполных
   снимков. Не снимать маркер SQL-командой и не принудительно менять revision.
   Ошибку БД/cleanup сначала устранить; мгновенный rollback при неполном снимке
   не обещается. Если это невозможно, использовать заранее проверенный restore/PITR
   как отдельную операцию восстановления, не автоматический downgrade.
3. Подготовить неизменённый проверенный пакет предыдущей версии schema29 (manifest
   привязан к `7feafc3`; если production-пакет другой, необходим отдельный review).
   Выполнить release tool с `--action rollback --previous-backend <old/backend>`
   и теми же доверенными manifest/digest/project/service. Он явно выполнит
   **31→30→29** (либо **30→29**) и проверит прежним launcher schema29.
4. Только после успешного старого preflight запустить старый image в контролируемом
   `--rollback` режиме (lifespan schedulers выключены). Нормальные jobs включать
   отдельным решением после проверки. Старую версию на 30/31 не запускать.
5. Downgrade удаляет новые служебные поля/refresh-state и триггеры, но сохраняет
   оставшиеся RFM snapshots, активный указатель, продажи и историю импортов.
   Уже удалённую избыточную историю снимков downgrade **не восстанавливает**;
   её восстановление возможно только из backup. Публикация/источники не теряются.

## Остаточные риски и ответы

- **29→30 безопасно?** Проверено на локальной PostgreSQL, миграция не изменена;
  выполнять только явным проверенным job при остановленных процессах. Для этой
  новой версии обязательна и следующая миграция 31.
- **Новая версия без потери существующих данных?** Миграции не удаляют продажи,
  историю импортов или клиентов источника. Retention преднамеренно удаляет
  избыточные аналитические поколения; активный и три предыдущих сохраняются.
- **Автоматический пересчёт?** Существующий durable debounce/refresh worker сохранён;
  после импорта и стабилизации источника рассчитывается новая генерация.
- **Автоматическая очистка?** Независимый worker обрабатывает durable intent
  пакетами; после ошибки действует backoff, после рестарта обработка продолжается.
- **19 ГБ?** Реальные свободный диск, длительность первоначального backlog,
  concurrent report latency, поведение реплик/PITR и full-scale WAL здесь не
  подтверждены. Лаборатория до 1 млн строк не заменяет репетицию 15,26 млн строк
  и не даёт права на неконтролируемый production-запуск.

## Изменённые файлы

- [backend/alembic/versions/20261217_31_rfm_retention_hardening.py](../backend/alembic/versions/20261217_31_rfm_retention_hardening.py)
- [backend/app/config.py](../backend/app/config.py)
- [backend/app/main.py](../backend/app/main.py)
- [backend/app/models/rfm.py](../backend/app/models/rfm.py)
- [backend/app/services/background_workers.py](../backend/app/services/background_workers.py)
- [backend/app/services/rfm_retention.py](../backend/app/services/rfm_retention.py)
- [backend/app/services/rfm_snapshot.py](../backend/app/services/rfm_snapshot.py)
- [backend/scripts/benchmark_rfm_retention.py](../backend/scripts/benchmark_rfm_retention.py)
- [backend/scripts/rebuild_rfm_snapshot.py](../backend/scripts/rebuild_rfm_snapshot.py)
- [backend/start_backend.py](../backend/start_backend.py)
- [backend/tests/test_rfm_hardening.py](../backend/tests/test_rfm_hardening.py)
- [backend/tests/test_rfm_retention.py](../backend/tests/test_rfm_retention.py)
- [backend/tests/test_rfm_schema_release.py](../backend/tests/test_rfm_schema_release.py)
- [backend/tests/test_schema25_startup.py](../backend/tests/test_schema25_startup.py)
- [deploy/rfm_hardening_manifest.json](../deploy/rfm_hardening_manifest.json)
- [docs/rfm_hardening_benchmark_results.json](../docs/rfm_hardening_benchmark_results.json)
- [docs/rfm_optimization_report.md](../docs/rfm_optimization_report.md)
- [docs/rfm_production_hardening_report.md](../docs/rfm_production_hardening_report.md)
- [docs/rfm_production_readiness_audit.md](../docs/rfm_production_readiness_audit.md)
- [tools/rfm_schema_release.py](../tools/rfm_schema_release.py)
