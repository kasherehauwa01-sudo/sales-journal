# PR #209 — устранение RFM-01, RFM-02 и RFM-03

## 1. Executive Summary

Исправления подготовлены в `fix/rfm-lock-and-downgrade-safety` от
`d572921773e6715d7b84acaf60f8db14e9b7c92a`. Закрыта возможность начинать
новую SQL-транзакцию от runtime, утратившего PostgreSQL-сессию с блокировкой.
Прямой online Alembic downgrade защищён до чтения текущей ревизии и проверки
retiring. Захват и освобождение advisory lock защищены от отмены и повторной
отмены. Миграции 29–31, формулы RFM и ранее опубликованные ветки сохранены.

## 2. Исходные проблемы

Результаты воспроизведения исходного HEAD приведены в
[финальном независимом ревью](rfm_pr209_final_independent_review.md).
Там подтверждены продолжение работы после потери runtime-сессии,
исчезновение метки при прямом downgrade одновременно с порцией очистки
и сохранение session-lock в пуле при отмене вокруг commit захвата.

## 3. Причины RFM-01

Сеансовый SCHEMA_LOCK жил на одном выделенном из пула подключении.
Операции FastAPI и фоновых задач брали другие подключения. Закрытие
PostgreSQL-сессии освобождало блокировку без уведомления остальных
операций. Проверка ревизии при старте защищала только момент запуска.

## 4. Исправление RFM-01

[RuntimeLock](../backend/app/services/runtime_lock.py) фиксирует backend PID
и время старта сеанса, проверяет shared lock в той же базе. Heartbeat идёт
по исходному соединению раз в 250 мс, с дедлайном 1 с на пробу. Неуспех
необратимо переводит экземпляр в отказ. Supervisor отменяет worker, а
lifespan дожидается cleanup. Health и middleware возвращают 503
с `runtime_lock=lost`. Повторно войти в штатную работу можно через
новый lifespan с новым соединением и повторной проверкой revision.

Heartbeat не является единственной защитой. На начале каждой транзакции
основного engine PostgreSQL сначала берётся shared **transaction-level**
SCHEMA_LOCK, затем одним запросом проверяется оригинальный сеанс. Если
проверка не проходит, SQL пользователя не выполняется, соединение
бракуется, а runtime переходит в отказ. Если первоначальный сеанс
теряется после успешной проверки, уже начатая транзакция остаётся под
transaction-lock. Exclusive DDL в это время получить нельзя. При
отмене worker действующая порция retention откатывается, предыдущие
commit сохранены. [FastAPI lifecycle](../backend/app/main.py#L15)

## 5. Причины RFM-02

Миграция 31 проверяла retiring до DDL. Прямой вызов Alembic не брал
RFM_LOCK, в отличие от release tool. Cleaner мог зафиксировать
частичную очистку после SELECT и до удаления столбца. Дальнейший
downgrade убирал маркер у неполного поколения.

## 6. Исправление RFM-02

[Online Alembic env](../backend/alembic/env.py) получает transaction-level
RFM_LOCK до чтения текущей ревизии и расчёта плана. При источнике 31 нужен
также exclusive transaction-level SCHEMA_LOCK. Оба захвата nonblocking.
Штатный release tool уже держит эти ключи на том же физическом соединении.
Команды Alembic, помеченные как немутирующие (в том числе `current`),
сохраняют доступ к проверке ревизии без блокировки миграции.
Проверка retiring из неизменённой 31 и DDL теперь выполняются в одной
защищённой транзакции, также при прямом `alembic downgrade`. Ошибка
отменяет этот шаг без снятия маркера. Старые launcher-переходы, в которых
родитель держит SCHEMA_LOCK, остаются совместимы ниже 31. Отдельная миграция
не нужна — меняется согласование операций, а не схема.

## 7. Причины RFM-03

Старый helper входил в `try/finally` только после commit захвата.
Отмена между предоставлением сеансового lock и завершением commit могла
вернуть подключение в пул с lock. При отдельном эксперименте отмена
блокирующего `pg_advisory_lock` также показала, что завершение coroutine
и закрытие сокета не всегда мгновенно снимают ожидающий запрос на сервере.

## 8. Исправление RFM-03

[Advisory helper](../backend/app/services/source_control.py) регистрирует
ответственность за освобождение перед первой попыткой. Неопределённый
результат acquire/commit означает инвалидирование физического сеанса.
Известное владение освобождается после rollback незакрытой транзакции,
результат unlock проверяется. Cleanup дожидается завершения даже после
повторной отмены и затем возвращает отмену вызывающей стороне. Ошибка
очистки логируется. Ожидающий режим сохраняет семантику ожидания через
nonblocking try-lock и паузы без открытой транзакции. Каталожный helper,
содержавший тот же паттерн захвата, использует общий код, сохраняя свой
`SyncBusy` контракт. Синхронные release и launcher удерживают locks на
выделенных соединениях с PostgreSQL NullPool. RFM xact-locks принадлежат
транзакции и не требуют session-level unlock.

## 9. Изменённые файлы

| Файл | Назначение |
|---|---|
| `backend/app/services/runtime_lock.py`, `backend/app/main.py` | Lease, контроль сессии, транзакционная защита, отказ и остановка worker |
| `backend/app/services/source_control.py`, `backend/app/services/catalog_sync.py` | Cancellation-safe session locks и повторное использование helper |
| `backend/alembic/env.py` | Общий guard online миграций |
| `backend/tests/test_rfm_lock_safety.py`, `backend/tests/test_catalog_directory.py` | PostgreSQL-регрессии и совместимость catalog fixture |
| `deploy/rfm_hardening_manifest.json` | Контрольные суммы изменённых исходников, включая новый runtime service |
| Этот отчёт | Доказательства, ограничения, локальные результаты |

Незакоммиченный предыдущий отчёт ревью не затронут и не включается в коммит.

## 10. Новые тесты

В [test_rfm_lock_safety.py](../backend/tests/test_rfm_lock_safety.py):
- Потеря исходного PostgreSQL backend во время фактического DELETE,
  отказ получения exclusive schema-lock до rollback, возврат 503, отказ
  новой SQL-транзакции, сохранность данных, доступность блокировок после
  rollback и продолжение из нового lifespan.
- Первая SQL-транзакция после потери соединения отклонена ещё до heartbeat.
- Прямой online CLI downgrade при занятом RFM-lock, затем повторные отказы
  при commit частичной порции, продолжение cleanup и успешный downgrade.
- Прекращение сессии прямо во время проверки retiring сохраняет schema31,
  метку и количество строк. Блокировки после отказа доступны.
- Реальное PostgreSQL contention и отмена до acquire, на границе успешного
  commit захвата, внутри тела и во время unlock. В каждом случае повторная
  отмена, независимое получение lock, проверка pool и числа соединений.

## 11. PostgreSQL integration tests

Расширенный набор: **169 passed, 257 skipped**, 234,25 с. Исходный ориентир —
154/257. Дополнительно прошли восемь регрессий безопасности и семь проверок
каталога: шесть на локальной базе `catalog_sync_test` и одна отдельно
включённая проверка API helper.
Выполнены upgrade 29 → 30 → 31 и rollback 31 → 30 → 29 с запуском прежнего
backend, проверен запрет отката при наличии marker. Calltrack выполнен с
проверенным checkout `d9fab22`. Все PostgreSQL URL указывали на локальный
контейнер, тесты использовали схемы с уникальными именами.

## 12. Стресс-тесты

Запуск с `RFM_SAFETY_STRESS_CYCLES=20`. Число тестовых функций не равно числу
циклов: циклы выполнены внутри функций. Успех проверялся фактическими SQL
запросами, а не только HTTP.

| Сценарий | Циклы | Проверяемый итог |
|---|---:|---|
| Потеря исходной runtime-сессии во время DELETE | 20 | Worker отменён; порция откатилась; новые транзакции отвергнуты; guard недоступен до rollback |
| Новый runtime и продолжение cleaner | 20 | Новая сессия и проверенная версия; сохранены active + 3 полных, всего 12 клиентских строк; доступность обоих locks и отсутствие оставшихся соединений |
| Попытка прямого downgrade после commit частичной порции | 20 | Отказ; строка состояния, retiring marker, active pointer и счётчик живых строк не изменились; lock доступен после отказа |
| Отмена до acquire, на границе commit, внутри операции и во время unlock | 80 (20 на фазу) | Двойная отмена; независимое получение ключа; безопасная сессия пригодна для повторного использования; неопределённая сессия не остаётся в пуле |

Финальный повтор прошёл: **8 тестовых функций за 60,87 с**, без падений
и пропусков. Функции охватывают все циклы выше. Сценарий прямого Alembic
повторён при незакоммиченном DELETE настоящего cleaner. В этот момент
`alembic current` отработал, а downgrade получил отказ. Отдельные проверки
покрыли потерю guard-соединения во время проверки retiring и попытку новой
транзакции до heartbeat.

Дополнительный SIGKILL-прогон на одноразовой БД: после DELETE, до commit,
дочерний процесс получил SIGKILL. Откатилась текущая порция, завершённая
осталась. Следующий cleaner закончил с поколениями 3–6, active=6,
12 клиентскими строками и 6 подтверждёнными удалениями. Журналы и JUnit
сохранены в `/workspace/rfm-pr209-remediation`.

## 13. Полный backend/frontend test report

| Набор | До | После |
|---|---|---|
| Полный backend | 1209 passed, 360 skipped | **1223 passed, 354 skipped**, 747,96 с |
| Расширенный backend | 154 passed, 257 skipped | **169 passed, 257 skipped**, 234,25 с |
| Frontend | 165 passed | **165 passed**, 18 файлов, без пропусков |
| Frontend build | — | **Успешно**. Vite предупредил о чанках больше 500 кБ |

Полный backend: 0 падений, 0 ошибок подготовки, одно предупреждение.
Разница: +8 регрессий, +6 ранее пропущенных PostgreSQL-тестов каталога.
Остановленный по запросу промежуточный прогон не учтён. Итоговый полный
pytest и финальный стресс выполнены на конечной версии кода и тестов.
В приложении перечислены все пропуски полного и расширенного наборов
с причинами из JUnit.

## 14. Ruff и compile

Ruff 0.17.8: **1665** диагностик против 1667 исходных, новых нет.
Python compile прошёл для всех отслеживаемых и двух новых Python-файлов.
Manifest проверен по **196 файлам**, SHA256
`d7b615bb3217bb64f3e26156ffb4ae3ba76e957a40e69b4a5c2e83d4f232bb84`.
Миграции 29–31 байтово совпадают с исходным HEAD. `git diff --check` прошёл.

## 15. Git diff

Исходный HEAD сверялся с опубликованным SHA feature-ветки и PR.
`origin/main` на момент проверки — `b945505787dc5ce1de16eaabbaa39e27432ed047`.
Изменения предназначены для одного локального коммита, без push или изменения
PR #209. `git diff --check`, байтовая проверка опубликованных миграций
и manifest описаны в результатах проверок.

## 16. Оставшиеся ограничения

Проверка рассчитана на прямой PostgreSQL или пул в session mode.
Защищён основной SQLAlchemy engine backend. Внешние SQL-клиенты, старые версии,
особый запуск `--lifespan off`, а также документы SQL, исполненные вручную
в обход online Alembic env, не получают этих гарантий. На окно release
по-прежнему нужно останавливать backend, внешних writers и jobs.
Отмена уже отправленных внешних действий (FTP, HTTP, SMTP) зависит от
кооперативного завершения. SQL-транзакции, которые начались до потери lease,
защищены xact-lock до завершения. HTTP health может заметить отказ не раньше
обнаружения, а новая SQL-транзакция не ждёт heartbeat. Периодический
try-lock не гарантирует строгую FIFO очередность ожидания.

## 17. Риски

Дополнительная SQL-проверка на начале транзакции и более частые проверки
пула требуют измерить накладные расходы в репетиции на сопоставимой копии
под импортом и отчётами. Новые замеры WAL на production не выполнялись.
До production необходимы репетиция upgrade/rollback, проверка backup/PITR,
диска и отставания реплик, обслуживание в контролируемом окне, алерты
на freshness, cleanup backoff и `runtime_lock=lost`. При устойчивом
отказе нужен перезапуск экземпляра, а не снятие блокировок вручную.

## 18. Итоговый вердикт

**FIXED AND VERIFIED** на проверенной изолированной PostgreSQL.
Все три дефекта закрыты перечисленными регрессиями, полными и повторными
проверками. Готовность к production требует отдельно закрыть условия
из разделов 16–17.

План переноса по отдельному подтверждению: сверить HEAD и ancestry PR #209,
перенести локальный коммит в `feat/rfm-production-hardening`, проверить
manifest и регрессии на итоговом SHA, выполнить обычный push и проверить
CI/статус существующего PR. Merge и production rollout — отдельные решения.

## Приложение. Все пропущенные backend-тесты и причины

Перечень сформирован из двух отчётов JUnit. Повторяющиеся тесты указаны один раз.

<details><summary>99 — Audited external SALES_UPDATE_SCHEMA26_SOURCE required</summary>

- `backend.tests.test_schema27_recovery::test_archive_failure_retains_marker_and_normal_backend` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_backend_failure_restores_original_bridge_and_marker[backend-health]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_backend_failure_restores_original_bridge_and_marker[backend-int]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_backend_failure_restores_original_bridge_and_marker[backend-noop]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_backend_failure_restores_original_bridge_and_marker[backend-term]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_backend_failure_restores_original_bridge_and_marker[backend-up]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_backend_failure_restores_original_bridge_and_marker[neutral-term]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_backend_failure_restores_original_bridge_and_marker[normal-process]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_backend_failure_restores_original_bridge_and_marker[pg-lost]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_frontend_failure_preserves_backend_and_resume[frontend-health]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_frontend_failure_preserves_backend_and_resume[frontend-int]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_frontend_failure_preserves_backend_and_resume[frontend-term]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_frontend_failure_preserves_backend_and_resume[frontend-up]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_generator_no_overwrite_and_static_checks` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_interrupted_switching_refuses_blind_retry` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_marker_tampering_refused_before_operations` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_preflight_refusal_keeps_running_recovery_unchanged[control-busy]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_preflight_refusal_keeps_running_recovery_unchanged[disk]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_preflight_refusal_keeps_running_recovery_unchanged[history-running]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_preflight_refusal_keeps_running_recovery_unchanged[image-new-locks]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_preflight_refusal_keeps_running_recovery_unchanged[launcher-drift]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_preflight_refusal_keeps_running_recovery_unchanged[protected-drift]` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_recovery_refuses_schema26_without_ddl` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_recovery_success_schema27_no_ddl` — полный backend, расширенный.
- `backend.tests.test_schema27_recovery::test_resume_refuses_server_only_config_drift` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[activated-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[applied-config]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[backend-health]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[backend-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[backend-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[backend-up]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[candidate-check]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[frontend-image-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[history-created]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[migration-25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[migration-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[migration-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[pg-lost]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_actual27_uses_old_pinned_image_with_bridge_not_native26[settings-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_exact_transition_consent_no_old_flags_or_build[20261022_24-args1]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_exact_transition_consent_no_old_flags_or_build[20261030_25-args0]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_exact_transition_consent_no_old_flags_or_build[20261109_26-args3]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_exact_transition_consent_no_old_flags_or_build[20261109_26-args5]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_exact_transition_consent_no_old_flags_or_build[20261109_26-args6]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_exact_transition_consent_no_old_flags_or_build[20261109_26-args7]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_exact_transition_consent_no_old_flags_or_build[20261109_26-args8]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_exact_transition_consent_no_old_flags_or_build[20261111_27-args4]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_exact_transition_consent_no_old_flags_or_build[20261112_28-args2]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_existing_checksum_is_not_overwritten_and_no_partial_output` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_failed_stop_or_uncommitted_ddl_restores_source26[backend-stop-before]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_failed_stop_or_uncommitted_ddl_restores_source26[backend-stop-delayed]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_failed_stop_or_uncommitted_ddl_restores_source26[backend-stop-lying]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_failed_stop_or_uncommitted_ddl_restores_source26[backend-stop]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_failed_stop_or_uncommitted_ddl_restores_source26[migration-24]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_frontend_error_does_not_rollback_committed_backend[frontend-health]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_frontend_error_does_not_rollback_committed_backend[frontend-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_frontend_error_does_not_rollback_committed_backend[frontend-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_generator_deterministic_no_overwrite_and_26_unchanged` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_matching27_update_no_ddl_and_frontend_can_rollback_separately` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_native26_to27_guard_settings_idle_history_and_old_models_bridge[False-20261109_26]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_native26_to27_guard_settings_idle_history_and_old_models_bridge[True-20261109_26]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_noop_recovery_rpc_and_empty_container_id_are_not_success[rollback-empty-id]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_noop_recovery_rpc_and_empty_container_id_are_not_success[rollback-identity]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_orphan_job_stops_before_actual_revision_classification[migration-running-25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_orphan_job_stops_before_actual_revision_classification[migration-running]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_partial_commit_blocks_blind_restart[migration-kill]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_partial_commit_blocks_blind_restart[migration-running-25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_partial_commit_blocks_blind_restart[migration-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[command-alembic]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[command-schema25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[control-busy]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[dirty]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[disk]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[git-release]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[guard-before-ddl]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[history-running]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[image-alembic]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[image-entrypoint]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[image-new-locks]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[launcher-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[launcher-extract]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[lock-busy]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[migration-graph]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[migration-hash]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[old-entrypoint]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[old-preflight]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[protected-duplicate]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[protected-empty]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[protected-failed]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[pull]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_preflight_refusal_never_stops_backend_or_changes_yaml[unknown-launcher]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_real_coproc_all_six_locks_and_repeated_fd_io[False]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_real_coproc_all_six_locks_and_repeated_fd_io[True]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_success_quiesces_before_ddl_and_preserves_chain_and_configuration` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_unverified_recovery_keeps_marker_and_all_backups[pg-rollback-busy]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_unverified_recovery_keeps_marker_and_all_backups[recovery-settings-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_unverified_recovery_keeps_marker_and_all_backups[rollback-health]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_unverified_recovery_keeps_marker_and_all_backups[rollback-up-before]` — полный backend, расширенный.
- `backend.tests.test_updater_schema27::test_unverified_recovery_keeps_marker_and_all_backups[rollback-wrong-runtime]` — полный backend, расширенный.

</details>

<details><summary>97 — Reviewed external updater26 required</summary>

- `backend.tests.test_schema28_recovery::test_recovery28_backend_failure[backend-health]` — полный backend, расширенный.
- `backend.tests.test_schema28_recovery::test_recovery28_backend_failure[backend-up]` — полный backend, расширенный.
- `backend.tests.test_schema28_recovery::test_recovery28_backend_failure[normal-process]` — полный backend, расширенный.
- `backend.tests.test_schema28_recovery::test_recovery28_frontend_resume[frontend-health]` — полный backend, расширенный.
- `backend.tests.test_schema28_recovery::test_recovery28_frontend_resume[frontend-up]` — полный backend, расширенный.
- `backend.tests.test_schema28_recovery::test_recovery28_success_no_ddl` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_archive_failure_safe_resume` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_config_drift_preserves_backend_and_marker` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_failure_restores_bridge29_and_keeps_marker[backend-health]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_failure_restores_bridge29_and_keeps_marker[backend-int]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_failure_restores_bridge29_and_keeps_marker[backend-noop]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_failure_restores_bridge29_and_keeps_marker[backend-term]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_failure_restores_bridge29_and_keeps_marker[backend-up]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_failure_restores_bridge29_and_keeps_marker[neutral-term]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_failure_restores_bridge29_and_keeps_marker[normal-process]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_failure_restores_bridge29_and_keeps_marker[pg-lost]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_frontend_failure_resume_never_restarts_committed_backend[frontend-health]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_frontend_failure_resume_never_restarts_committed_backend[frontend-int]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_frontend_failure_resume_never_restarts_committed_backend[frontend-term]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_frontend_failure_resume_never_restarts_committed_backend[frontend-up]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_interrupted_ambiguous_switch_no_blind_resume` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_marker_tamper_refused` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_preflight_refuses_without_mutation[control-busy]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_preflight_refuses_without_mutation[disk]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_preflight_refuses_without_mutation[history-running]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_preflight_refuses_without_mutation[image-new-locks]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_preflight_refuses_without_mutation[launcher-drift]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_preflight_refuses_without_mutation[protected-drift]` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_success_and_marker_last_no_ddl` — полный backend, расширенный.
- `backend.tests.test_schema29_recovery::test_wrong_schema_refused_without_ddl` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_explicit_success_keeps_chain_and_no_build` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[activated-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[backend-health]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[backend-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[backend-up]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[history-running]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[image-new-locks]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[migration-24]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[migration-25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[migration-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[pg-lost]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_failures_preserve_checkpoints_and_restore_appropriate_image[settings-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_frontend_failure_never_reverts_healthy_backend28[frontend-health]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_frontend_failure_never_reverts_healthy_backend28[frontend-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_frontend_failure_never_reverts_healthy_backend28[frontend-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_generators_no_overwrite_and_static` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_rejects_wrong_transition_no_blind_repeat[20261109_26-args2]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_rejects_wrong_transition_no_blind_repeat[20261111_27-args0]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_rejects_wrong_transition_no_blind_repeat[20261111_27-args3]` — полный backend, расширенный.
- `backend.tests.test_updater_schema28::test_rejects_wrong_transition_no_blind_repeat[20261112_28-args1]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_existing29_ordinary_update_has_no_ddl` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[activated-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[applied-config]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[backend-health]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[backend-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[backend-up]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[control-busy]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[dirty]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[disk]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[guard-before-ddl]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[history-running]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[image-new-locks]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[launcher-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[lock-busy]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[migration-24]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[migration-25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[migration-graph]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[migration-hash]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[migration-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[migration-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[normal-process]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[pg-lost]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_failure_preserves_checkpoint_and_uses_actual_schema[settings-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_frontend_failure_keeps_verified_backend29[frontend-health]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_frontend_failure_keeps_verified_backend29[frontend-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_frontend_failure_keeps_verified_backend29[frontend-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_generator_cli_never_overwrites_input_output_or_sidecar[prepare_schema29_recovery]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_generator_cli_never_overwrites_input_output_or_sidecar[prepare_schema29_updater]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_migrate_success_and_normal_update_never_build` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_normal29_failure_has_durable_marker_and_bridge` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_protected_valid_record_cannot_mask_failed_job` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_protocol29_rejects_malformed_context_and_accepts_noise` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_single_service_update_on29_preserves_other_service[--backend-only-backend-frontend]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_single_service_update_on29_preserves_other_service[--frontend-only-frontend-backend]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_six_lock_guard_real_coproc_descriptors[False]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_six_lock_guard_real_coproc_descriptors[True]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_source_pins_static_determinism_and_unchanged28` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_tags_and_invalid_ids_refused_before_operations[prepared]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_tags_and_invalid_ids_refused_before_operations[sha256:123]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_tags_and_invalid_ids_refused_before_operations[sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_unknown_image_id_and_resource_floor_refused` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_wrong_transition_refused_before_switch[20261111_27-args2]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_wrong_transition_refused_before_switch[20261112_28-args0]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_wrong_transition_refused_before_switch[20261112_28-args3]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_wrong_transition_refused_before_switch[20261112_28-args4]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_wrong_transition_refused_before_switch[20261112_28-args5]` — полный backend, расширенный.
- `backend.tests.test_updater_schema29::test_wrong_transition_refused_before_switch[20261114_29-args1]` — полный backend, расширенный.

</details>

<details><summary>56 — SALES_UPDATE_TEST_SCRIPT is required</summary>

- `backend.tests.test_updater_schema26::test_actual_import_preflight_checks_target_specific_locks[20261030_25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_actual_import_preflight_checks_target_specific_locks[20261109_26]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_bad26_recovery_is_critical_and_preserves_every_checkpoint[pg-rollback-busy]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_bad26_recovery_is_critical_and_preserves_every_checkpoint[recovery-settings-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_bad26_recovery_is_critical_and_preserves_every_checkpoint[rollback-health]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_bad26_recovery_is_critical_and_preserves_every_checkpoint[rollback-up-before]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_bad26_recovery_is_critical_and_preserves_every_checkpoint[rollback-wrong-runtime]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[applied-config]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[backend-health]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[backend-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[backend-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[backend-up]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[candidate-check]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[frontend-image-drift]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[migration-25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[migration-int]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[migration-term]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_committed26_recovers_old_image_with26_bridge[pg-lost]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_exact_migration_consent_and_no_shortcuts[args0-20261030_25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_exact_migration_consent_and_no_shortcuts[args1-20261030_25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_exact_migration_consent_and_no_shortcuts[args2-20261022_24]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_exact_migration_consent_and_no_shortcuts[args3-20261030_25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_exact_migration_consent_and_no_shortcuts[args4-20261030_25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_frontend_error_keeps_committed26_backend` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_interrupted_quiesce_is_settled_by_a_known_old_container[backend-stop-before]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_interrupted_quiesce_is_settled_by_a_known_old_container[backend-stop-delayed]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_interrupted_quiesce_is_settled_by_a_known_old_container[backend-stop-lying]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_legacy25_image_is_not_a_downgrade_path_on26` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_named_job_is_stopped_before_26_outcome_classification[False]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_named_job_is_stopped_before_26_outcome_classification[True]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_native_25_to26_guard_binding_and_old_models_bridge[False-keys0-20261030_25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_native_25_to26_guard_binding_and_old_models_bridge[True-keys1-20261030_25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_native_25_to26_guard_binding_and_old_models_bridge[True-keys2-20261030_25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_native_25_to26_guard_binding_and_old_models_bridge[True-keys3-20261030_25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_old_frontend_can_be_installed_alone_on26` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_power_loss_retains_marker_and_blocks_blind_retry` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_precommit_failure_restarts25_only_after_quiesce_started[backend-stop]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_precommit_failure_restarts25_only_after_quiesce_started[migration-24]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_prepared_success_and_matching_schema_never_build_or_remigrate[20261030_25-args0]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_prepared_success_and_matching_schema_never_build_or_remigrate[20261109_26-args1]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_prepared_success_and_matching_schema_never_build_or_remigrate[20261109_26-args2]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[command-alembic]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[command-schema25]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[dirty]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[disk]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[image-alembic]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[image-entrypoint]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[image-new-locks]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[launcher-extract]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[lock-busy]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[old-entrypoint]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[old-preflight]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[pull]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_stage_failures_do_not_stop_or_replace_working25[unknown-launcher]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_transient_old_http200_is_not_proof_of_finished_recovery[rollback-empty-id]` — полный backend, расширенный.
- `backend.tests.test_updater_schema26::test_transient_old_http200_is_not_proof_of_finished_recovery[rollback-identity]` — полный backend, расширенный.

</details>

<details><summary>44 — External production updater is intentionally not stored in Git</summary>

- `backend.tests.test_update_sales_external::test_explicit_legacy_all_mode_still_supported` — полный backend.
- `backend.tests.test_update_sales_external::test_failed_rollback_is_critical_preserves_artifacts_and_does_not_claim_success[pg-rollback-busy]` — полный backend.
- `backend.tests.test_update_sales_external::test_failed_rollback_is_critical_preserves_artifacts_and_does_not_claim_success[recovery-settings-drift]` — полный backend.
- `backend.tests.test_update_sales_external::test_failed_rollback_is_critical_preserves_artifacts_and_does_not_claim_success[rollback-health]` — полный backend.
- `backend.tests.test_update_sales_external::test_failed_rollback_is_critical_preserves_artifacts_and_does_not_claim_success[rollback-up-before]` — полный backend.
- `backend.tests.test_update_sales_external::test_failed_rollback_is_critical_preserves_artifacts_and_does_not_claim_success[rollback-wrong-runtime]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[applied-config]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[backend-health]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[backend-int]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[backend-term]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[backend-up]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[candidate-check]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[migration-25]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[migration-int]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[migration-term]` — полный backend.
- `backend.tests.test_update_sales_external::test_failure_after_schema_commit_restores_old_image_with_compatible_runtime[pg-lost]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[build]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[command-alembic]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[dirty]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[disk]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[image-alembic]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[image-entrypoint]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[lock-busy]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[migration-24]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[old-entrypoint]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[old-preflight]` — полный backend.
- `backend.tests.test_update_sales_external::test_failures_before_commit_preserve_old_container_and_yaml[pull]` — полный backend.
- `backend.tests.test_update_sales_external::test_frontend_failure_keeps_committed_backend_and_schema` — полный backend.
- `backend.tests.test_update_sales_external::test_frontend_only_never_migrates_or_restarts_backend` — полный backend.
- `backend.tests.test_update_sales_external::test_low_memory_stops_before_build_or_migration` — полный backend.
- `backend.tests.test_update_sales_external::test_migration_requires_explicit_consent` — полный backend.
- `backend.tests.test_update_sales_external::test_native_schema_job_requires_the_same_three_lock_session[False]` — полный backend.
- `backend.tests.test_update_sales_external::test_native_schema_job_requires_the_same_three_lock_session[True]` — полный backend.
- `backend.tests.test_update_sales_external::test_orphaned_migration_is_stopped_before_revision_classification_and_recovery[False]` — полный backend.
- `backend.tests.test_update_sales_external::test_orphaned_migration_is_stopped_before_revision_classification_and_recovery[True]` — полный backend.
- `backend.tests.test_update_sales_external::test_prepared_image_avoids_backend_build` — полный backend.
- `backend.tests.test_update_sales_external::test_real_coproc_duplicate_fds_survive_original_close[False]` — полный backend.
- `backend.tests.test_update_sales_external::test_real_coproc_duplicate_fds_survive_original_close[True]` — полный backend.
- `backend.tests.test_update_sales_external::test_recovery_delta_matches_real_compose_normalization` — полный backend.
- `backend.tests.test_update_sales_external::test_recovery_file_blocks_repeat_update_without_deleting_it` — полный backend.
- `backend.tests.test_update_sales_external::test_schema_python_payload_compiles_and_suppresses_raw_errors` — полный backend.
- `backend.tests.test_update_sales_external::test_sigkill_after_schema_commit_leaves_durable_marker_and_blocks_retry` — полный backend.
- `backend.tests.test_update_sales_external::test_success_and_idempotent_schema25_do_not_enable_automation_or_activate_recovery[20261022_24-args0]` — полный backend.
- `backend.tests.test_update_sales_external::test_success_and_idempotent_schema25_do_not_enable_automation_or_activate_recovery[20261030_25-args1]` — полный backend.

</details>

<details><summary>22 — ANALYTICS_SHADOW_TEST_DATABASE_URL required</summary>

- `backend.tests.test_analytics_delivery::test_postgres_delivery_migration_bootstrap_and_downgrade` — полный backend.
- `backend.tests.test_analytics_delivery::test_postgres_publication_auth_replay_bounded_frozen_run` — полный backend.
- `backend.tests.test_analytics_freshness::test_aviatorov_wholesale_corporate_filter_is_applied_before_features` — полный backend.
- `backend.tests.test_analytics_freshness::test_backwards_safe_date_blocks_without_rewriting_lifecycle` — полный backend.
- `backend.tests.test_analytics_freshness::test_missing_buyer_type_source_blocks_instead_of_using_all_clients` — полный backend.
- `backend.tests.test_analytics_freshness::test_other_department_file_is_not_evidence_for_aviatorov` — полный backend.
- `backend.tests.test_analytics_freshness::test_postgres_old_policy_checkpoint_replaced_without_import_dates` — полный backend.
- `backend.tests.test_analytics_freshness::test_real_upload_preserves_metadata_after_cleanup` — полный backend.
- `backend.tests.test_analytics_freshness::test_resume_new_revision_in_evaluate_preserves_frozen_date` — полный backend.
- `backend.tests.test_checked_startup::test_real_schema_revision_drift_and_migration_lock` — полный backend.
- `backend.tests.test_churn_automation_management::test_operator_policy_and_identity_are_explicit_versioned_and_fail_closed` — полный backend.
- `backend.tests.test_churn_automation_migration::test_automation_migration_defaults_and_preserves_shadow` — полный backend, расширенный.
- `backend.tests.test_churn_pilot::test_old_checkpoint_is_superseded_not_reused` — полный backend.
- `backend.tests.test_churn_pilot::test_scoped_positive_days_native_postgresql` — полный backend.
- `backend.tests.test_inactivity_shadow::test_postgres_disabled_superseded_and_leadership` — полный backend.
- `backend.tests.test_inactivity_shadow::test_postgres_feature_query_count_is_constant_for_client_batch` — полный backend.
- `backend.tests.test_inactivity_shadow::test_postgres_lifecycle_resume_no_duplicates_multiple_phones_and_report` — полный backend.
- `backend.tests.test_inactivity_shadow::test_postgres_normalization_features_and_rfm_mean_compatibility` — полный backend.
- `backend.tests.test_inactivity_shadow::test_postgres_report_keyset_diagnostics_missing_names_and_no_eager_calculation` — полный backend.
- `backend.tests.test_inactivity_shadow::test_postgres_same_phone_different_clients_no_change_events_and_unhealthy_source` — полный backend.
- `backend.tests.test_real_data_readiness::test_repeated_import_errors_do_not_count_unique_lost_sales_and_header_failure_is_zero_rows` — полный backend.
- `backend.tests.test_real_data_readiness::test_store_inactivity_does_not_use_global_rfm_or_other_buyer_groups` — полный backend.

</details>

<details><summary>14 — Dedicated localhost PG test URL required</summary>

- `backend.tests.test_calltrack_history_php_contract::test_real_pg_api_to_real_php_contract` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_authenticated_full_source_pagination_and_positive_rule` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_cancellation_closes_stream_and_releases_runtime_guard` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_changes_between_pages_fail_closed[delete]` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_changes_between_pages_fail_closed[insert_backdated]` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_changes_between_pages_fail_closed[move_client]` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_changes_between_pages_fail_closed[move_department]` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_changes_between_pages_fail_closed[update_document]` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_changes_between_pages_fail_closed[update_money]` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_changes_between_pages_fail_closed[update_other_field]` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_empty_history_and_no_similar_name_mixing` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_large_group_spans_stream_batches_and_pages_under_readonly_settings` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_one_http_response_is_repeatable_read_during_import` — полный backend.
- `backend.tests.test_calltrack_identity_history::test_timeout_is_not_empty_history_and_retry_works` — полный backend.

</details>

<details><summary>8 — Dedicated SNAPSHOT_PLAN_TEST_URL required</summary>

- `backend.tests.test_snapshot_plan_lab::test_both_timeouts_keep_two_plans` — полный backend.
- `backend.tests.test_snapshot_plan_lab::test_chunked_two_orders_sparse_ids_and_bounded_batches` — полный backend.
- `backend.tests.test_snapshot_plan_lab::test_comparison_detects_numeric_change` — полный backend.
- `backend.tests.test_snapshot_plan_lab::test_comparison_timeout_retains_successful_sql_plan_but_not_equivalence` — полный backend.
- `backend.tests.test_snapshot_plan_lab::test_later_completed_pair_only_compares_its_own_results` — полный backend.
- `backend.tests.test_snapshot_plan_lab::test_monthly_materialized_physical_contract_and_exact_results` — полный backend.
- `backend.tests.test_snapshot_plan_lab::test_success_both_directions_and_local_settings` — полный backend.
- `backend.tests.test_snapshot_plan_lab::test_timeout_continues_and_never_compares_incomplete_baseline` — полный backend.

</details>

<details><summary>2 — Explicit isolated PostgreSQL/MariaDB/HTTP stand required</summary>

- `backend.tests.test_churn_automation_e2e::test_real_worker_release_http_mariadb_budget_replay_and_completion[False]` — полный backend.
- `backend.tests.test_churn_automation_e2e::test_real_worker_release_http_mariadb_budget_replay_and_completion[True]` — полный backend.

</details>

<details><summary>1 — Audited external source required</summary>

- `backend.tests.test_schema26_preparer::test_audited_generation_is_deterministic_and_never_changes_input` — полный backend, расширенный.

</details>

<details><summary>1 — Disposable PostgreSQL fixture only</summary>

- `backend.tests.test_calltrack_buyers::test_real_postgres_buyer_paging_search_scope_activity_and_no_n_plus_one` — полный backend.

</details>

<details><summary>1 — Disposable PostgreSQL only</summary>

- `backend.tests.test_calltrack_category_details::test_real_postgres_combines_clients_before_top_10_and_top_20` — полный backend.

</details>

<details><summary>1 — Explicit existing synthetic fixture only</summary>

- `backend.tests.test_snapshot_full_fill_lab::test_stock_cli_asyncpg_application_owner_smoke` — полный backend, расширенный.

</details>

<details><summary>1 — Explicit isolated admin-review stand required</summary>

- `backend.tests.test_client_review_bootstrap::test_native_shadow_existing_admin_review_and_external_identity` — полный backend.

</details>

<details><summary>1 — Explicit isolated local Compose only</summary>

- `backend.tests.test_schema29_compose::test_real_transition_bridge_recovery_and_frontend_independence` — полный backend, расширенный.

</details>

<details><summary>1 — Explicit isolated schema24 Docker stand required</summary>

- `backend.tests.test_rollback_runtime::test_checked_old_runtime_preserves_all_data_and_restarts` — полный backend.

</details>

<details><summary>1 — Explicit local Docker fixture required</summary>

- `backend.tests.test_backend_container_shutdown::test_backend_sigterm_reaches_uvicorn_and_finishes_shutdown` — полный backend.

</details>

<details><summary>1 — Explicit local synthetic benchmark only</summary>

- `backend.tests.test_category_seasonality_postgres::test_snapshot_benchmark` — полный backend.

</details>

<details><summary>1 — Local Compose config only</summary>

- `backend.tests.test_updater_schema27::test_real_compose_build_reset_and_recovery_delta_preserve_overrides` — полный backend, расширенный.

</details>

<details><summary>1 — Requires disposable localhost analytics_test PostgreSQL</summary>

- `backend.tests.test_analytics_buyer_filter::test_large_buyer_filter_checks_and_overview_postgres` — полный backend.

</details>

<details><summary>1 — Requires disposable localhost catalog_perf_test</summary>

- `backend.tests.test_local_catalog_projection::test_repeatable_read_covers_all_new_query_batches` — полный backend.

</details>
