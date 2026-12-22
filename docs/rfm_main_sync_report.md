# Синхронизация RFM Production Hardening с main

| Ветка или контрольная точка | SHA |
|---|---|
| Исходная feature-ветка, локальная и на origin | `3c79b29f4e77f5c3686f8e614aa3ee3ef31e2109` |
| Полученный origin/main | `b945505787dc5ce1de16eaabbaa39e27432ed047` |
| Локальная контрольная точка `checkpoint/rfm-hardening-before-main-sync` | `3c79b29f4e77f5c3686f8e614aa3ee3ef31e2109` |

Исходное рабочее дерево было чистым. Git объединил деревья автоматически,
конфликтов не было. Родители merge-коммита — исходная feature-ветка и указанный
origin/main. SHA итогового коммита и состояние удалённой ветки проверяются через
Git после создания коммита.

Сохранены изменения main из PR #206, #207 и #208. В HoReCa сохранены XLS-вложение
для ОМиР, зависимость xlwt и обновление README. В динамике продаж сохранены
параметр `article` в HTTP-обработчике, сопоставление делений X с индексом данных,
даты сравниваемых периодов и дни недели для дневного графика. В двух добавленных
Python-тестах упорядочены импорты по результатам Ruff. Файлы `backend/app/main.py`,
`backend/app/services/background_workers.py` и `backend/start_backend.py`
совпадают с контрольной точкой.

## Миграции и manifest

Alembic имеет единственный head и цепочку
`20261114_29 → 20261116_30 → 20261217_31`. Launcher по умолчанию ожидает
`20261217_31`. Опубликованные миграции 29 и 30 побайтно совпадают с контрольной
точкой и проверяются по прежним SHA256. Файл миграции 31 также совпадает с
контрольной точкой. Downgrade 31 проверяет отсутствие снимков с `retiring_at`
до снятия защиты и удаления столбцов.

Manifest пересобран после объединения исходников. Проверены инвентарь и SHA256
195 файлов, а также закреплённые контрольные суммы миграций. SHA256 файла
`deploy/rfm_hardening_manifest.json`:

```
b738999d87878d23750cf9b3653e01e79dc95fef0f7a16c50cb913865c95837a
```

## Результаты проверок

| Проверка | Результат |
|---|---|
| RFM, retention, background maintenance, schema release, startup, migrations, исторические updater и тесты отчётов | 140 passed, 256 skipped, 1 failed, 237,84 с. Единственное падение — прежний тест updater28. |
| Динамика продаж, общие фильтры и HoReCa, отдельный прогон | 40 passed. Все четыре прежних падения с `NameError: article` устранены. |
| Полный frontend, первый прогон | 164 passed, 1 failed. Тест открытия карточки продажи в `ReportEnhancements.test.tsx` завершился по таймауту. |
| Полный frontend, повтор с одним worker и штатными таймаутами | 165 passed, 18 файлов, 84,01 с. |
| TypeScript и Vite | `npm run build` прошёл. |
| Ruff 0.17.8, `ruff check backend tools` | 1668 замечаний против 1676 на исходном HEAD. Новых диагностик нет, устранены восемь `F821` об `article`. |
| `py_compile` всех отслеживаемых Python-файлов | Прошёл. |
| `git diff --check` относительно обеих веток | Прошёл. |
| Полный backend pytest | 1202 passed, 360 skipped, 3 failed, 1 setup error, 776,77 с. |

Для расширенного и полного прогона PostgreSQL использованы локальные
`rfm_test`, `import_control_test` и `analytics_shadow_test`. Компоновочные
тесты schema25 включены через `SCHEMA25_COMPOSE_TESTS=1`. Пропуски отражают
условия самих тестов, в том числе запрос проверенных внешних артефактов и
отдельный opt-in для Compose-проверок schema29.

Предыдущий полный прогон: **1189 passed, 364 skipped, 7 failed, 1 setup error**.
Итоговая разница: **+13 прошедших, −4 пропущенных, −4 падения**, число ошибок
подготовки прежнее. Состав и настройки запуска также изменились: добавлены
тесты main, включены четыре Compose-проверки schema25, а дополнительные проверки
hardening, которые ранее выполнялись только в целевом наборе, вошли в полный
прогон. Список падений сократился ровно на четыре теста `article`.

Вне синхронизации остались известные ошибки из предыдущего прогона:

- Два параметра `test_runner_control_flow_with_fake_docker_only`: лабораторный
  runner сверяет рабочее дерево с закреплённым историческим кандидатом. Оба
  параметра падали уже на контрольной версии до синхронизации.
- `test_native_migration28_protected_settings_defaults_and_old_models`:
  исторический updater28 проверяет закреплённую checksum launcher, а тест
  передаёт текущий launcher. Закреплённая checksum сохранена.
- `test_http_contract_actual_router_and_sql`: ошибка подготовки, поскольку
  локальный checkout Calltrack отсутствует.

Новых падений относительно контрольного прогона нет. Эти ошибки остаются
видимыми в результатах. Код тестов и исторических guard не менялся для их обхода.

## Проверки безопасности RFM

| Свойство | Проверка |
|---|---|
| Размер пакета, активный снимок и три предыдущих полных поколения | `test_batches_mark_partial_preserve_four_and_forbid_reactivation` |
| Сохранность завершённых пакетов при отмене | `test_cancel_after_delete_keeps_previous_batches_and_retries` |
| Сохраняемая ошибка, backoff и сброс ошибки после успешного пакета | `test_failure_midway_durable_backoff_restart_and_monitoring`, `test_sql_error_rollback_backoff_doubles_and_success_clears`, `test_statement_timeout_persists_error_and_rolls_back_batch` |
| Возобновление после перезапуска процесса | `test_fresh_backend_process_resumes_committed_partial_retirement` |
| Отдельный worker cleanup, сериализация пакета и публикации | `test_pacing_shared_by_cleaners_and_publication_between_batches`, `test_publication_and_second_cleaner_wait_for_only_one_batch` |
| Отдельные publication_status и cleanup_status, HTTP 503 для ошибки очистки | `test_health_additive_contract_and_worker_degraded_status`, `test_health_exposes_worker_error_when_database_cannot_record_it` |
| Отказ downgrade при незавершённой очистке | `test_migration31_checks_and_partial_retirement_blocks_downgrade` |

SQL-проверки выполнены на локальной PostgreSQL с тестовыми базами. Проверки
динамики покрывают передачу article в текущий, предыдущий и прошлогодний периоды,
а frontend-проверки покрывают подписи оси и подсказок дневного графика.

Условия production-допуска из [отчёта hardening](rfm_production_hardening_report.md)
сохраняются. Требуются репетиция на сопоставимой копии, проверка backup/PITR,
запаса под WAL и окно остановки процессов записи. Эта синхронизация не включала
сборку Docker-образов, production-релиз или операции с production БД.
