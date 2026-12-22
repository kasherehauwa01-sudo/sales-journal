# RFM Coalescing & Retention: аудит готовности к production

> **Обновление после hardening (21 декабря 2026).** Этот документ сохраняет
> результаты аудита коммита `06d0ca4`. Исправления C1–C3 и новые фактические
> проверки описаны в [отчёте hardening](rfm_production_hardening_report.md).
> Новая версия требует схему **31**, переход **29 → 30 → 31** и явный откат
> **31 → 30 → 29**. Старый раздел о монолитном DELETE относится только к `06d0ca4`.
> Условия допуска для базы 19 ГБ остаются обязательными; прежние результаты тестов
> не подменяют новые измерения.

Дата проверки: 17 декабря 2026 года, UTC. Ветка: `feat/rfm-coalescing-retention`.
Проверен именно коммит **`06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a`**.
Все ссылки на приложение ниже закреплены на этом коммите, а не на изменяемой ветке.

В рамках аудита исходники, миграции и тесты репозитория не изменялись. Создан только
этот отчёт. Production не подключался, merge/push/deploy не выполнялись.
После отдельного разрешения пользователя миграции и DELETE/CASCADE выполнялись
исключительно в локальных одноразовых тестовых схемах PostgreSQL. Прежний отчёт
о реализации не использовался как доказательство результатов текущего запуска.
Объём около 19 ГБ, прежние 396 снимков /15,26 млн клиентских строк /около 11 ГБ
таблицы клиентов — исходные сведения пользователя, не замеры данного аудита.

## 1. Общий вердикт — READY WITH CONDITIONS

Защита активного поколения, атомарность публикации, межпроцессная сериализация,
сохранённое ожидание стабильности источника и повторная очистка подтверждены кодом
и локальными тестами. Ошибок, непосредственно удаляющих продажи либо активный
снимок, в проверенных путях не обнаружено. Это не гарантия отсутствия ошибок вне
исследованного кода или при отличающейся production-схеме. [BUILD] [PUBLISH] [CLEAN] [FKS]

**Не рекомендован немедленный неконтролируемый первый запуск на базе около 19 ГБ.**
Допуск требует репетиции первой очистки на копии сопоставимого объёма, измерения
свободного места/WAL/RAM, согласованного окна нагрузки, отдельного контроля ошибок
очистки и подготовленного перехода launcher 29→30. Причины — одна большая
транзакция удаления, отсутствие прогресса между неудачными попытками и строгая
проверка версии схемы. Эти условия ещё не подтверждены на production-подобном
объёме. [CLEAN] [LAUNCH] [PREFLIGHT]

## 2. Критические для допуска замечания

### C1. Первая очистка не разбита на ограниченные порции

Выбираются все неактивные поколения, кроме трёх последних, затем выполняется
**один DELETE** родителей с CASCADE клиентов в одной транзакции. Ограничения на
число удаляемых клиентов/поколений и проверка свободного диска отсутствуют.
`statement_timeout=300s` ограничивает отдельный SQL-запрос, не всю транзакцию;
`lock_timeout=1s` ограничивает ожидание блокировок. [CLEAN]

Если большой DELETE не укладывается в лимит, откатывается весь DELETE. Намерение
остаётся, следующая попытка повторяет тот же объём. WAL уже выполненной части
работы не «исчезает» из-за rollback. При нескольких backend попытки сериализованы,
но следующий экземпляр может повторить очистку вскоре после завершения предыдущей:
общего backoff/времени следующей попытки нет. Это подтверждённая структура кода;
**факт превышения 300 секунд на production не установлен**. [CLEAN] [TICK] [LOOP]

Условие допуска: успешная репетиция на сопоставимом числе клиентов/размере JSON,
запас диска и WAL, согласованный предел нагрузки и процедура остановки worker при
повторяющемся timeout. Если условия не выполняются, нужен отдельно согласованный
вариант порционной очистки/управления повторными попытками. Сам аудит его не внедряет.

### C2. Успешный статус RFM не доказывает успешную очистку

`cleanup_snapshots()` ловит обычную ошибку, пишет журнал и возвращает
`{"status":"error"}`. `refresh_tick()` игнорирует этот результат и может вернуть
`current`; `periodic()` тогда фиксирует `idle`, `last_success`, `error_code=None`.
CLI `--cleanup` печатает JSON, но не устанавливает ненулевой exit code для такого
результата. [CLEAN] [TICK] [LOOP] [CLI]

Это воспроизведено отдельно: после ошибки DELETE осталось шесть снимков и
`cleanup_pending=True`, при этом состояние periodic было `idle/current` без error_code.
Условие допуска: alert на `RFM cleanup failure`, длительное `cleanup_pending`,
рост/сохранение числа снимков >4, а не только на `/api/health`, `current` или код
выхода CLI. `/api/health` возвращает константный `ok`. [LIFE] [STATUS]

### C3. Штатный старый launcher не запускается на схеме 30

Миграция аддитивна относительно бизнес-таблиц, но старый launcher знает версии
лишь до 29 и проверяет точное равенство версии. Новый launcher по умолчанию требует
30. Исторический updater 29 закрепляет собственные SOURCE/TARGET и checksum
launcher; он не является updater 30. Это препятствие обычному rolling restart
старой версии после миграции и автоматическому rollback старым скриптом.
[OLDLAUNCH] [PREFLIGHT] [TARGET] [PIN]

Условие допуска: отдельная согласованная процедура 29→30 и возврата на 29, без
ослабления checksum и без обхода schema preflight. Проверка исторического bridge29
не является проверкой работы старого приложения с bridge30. [THIST] [LAUNCH]

## 3. Некритические замечания и границы гарантий

- **Нет безусловного запрета очистки при старте.** При пустом новом состоянии или
  `cleanup_pending=False` legacy-история не удаляется. Но `periodic()` делает первый
  вызов сразу, а tick начинает с cleanup: после рестарта с `cleanup_pending=True`
  массовая очистка может начаться сразу, без нового расчёта в этом процессе.
  Это обеспечивает retry, но противоречит буквальному прочтению «никогда не удалять
  при старте». Нужна явная договорённость об этом исключении. [LOOP] [TICK] [CLEAN] [TRETRY]
- **Debounce — окно тишины, а не транзакция серии файлов.** `queued/processing`
  входят в наблюдаемую подпись, но не блокируют расчёт навсегда. При очереди без
  прогресса дольше окна и без живого владельца SOURCE_LOCK расчёт возможен до
  обработки отложенного файла. Позднее изменение будет обнаружено и потребует
  ещё одного расчёта. Непрерывный поток изменений, напротив, может откладывать
  обновление неопределённо долго. Фиксированного SLA «один расчёт на любую серию»
  реализация не даёт. [OBS] [BUILD] [TCOALESCE]
- **Порог свободной RAM не ограничивает пик.** Проверка 256 МиБ выполняется до/после
  крупных этапов, но агрегаты, массивы дат и результат `.all()` загружаются целиком.
  Возможны OOM и конкуренция за DB RAM/I/O при достаточном свободном месте на диске.
  Объём БД 19 ГБ не определяет требуемую RAM. [MEM] [ROWS] [SCORE] [BUILD]
- **Нет общего supervisor фоновой группы.** Обычные ошибки операций перехватываются,
  но нештатное завершение самой группы/ошибка до входа в periodic не перезапускает
  её. Здоровье фоновых задач не отражается в health endpoint. Нормальный shutdown
  корректен, но жёсткая верхняя граница его времени не гарантирована: отмена
  ожидает завершения блокирующего thread. [LIFE] [WORK] [LOOP] [THREAD]
- Число удалённых клиентов в журнале — сумма `client_count`, проверенного при
  публикации, а не `RETURNING` реально удалённых клиентских строк. Это корректно
  при соблюдении неизменяемости снимков и отсутствии внешней порчи данных; при
  ручном изменении старых поколений метрика может отличаться. [PUBLISH] [CLEAN]
- «Последние» неактивные поколения выбираются по `calculated_at DESC, id DESC`.
  Время берётся из backend; при разных хостах нужны синхронизированные часы.
  Это влияет на debounce/порядок истории, но активный ID всё равно исключается.
  [PUBLISH] [OBS] [CLEAN]

## 4. Проверка шести технических разделов

### 4.1. Background lifecycle и автоматический пересчёт

Цепочка подтверждена: Docker запускает checked launcher → обычный Uvicorn с
lifespan → `main.lifespan` создаёт одну задачу `background_workers.run()` → внутри
один `periodic("rfm", ...)` вызывает `refresh_tick(engine)`. В обычном пути второй
регистрации в `backend/app` не найдено. Режим `--rollback` намеренно добавляет
`--lifespan off`, поэтому в нём ни пересчёт, ни очистка автоматически не работают.
[DOCKER] [LAUNCH] [LIFE] [WORK]

Первый tick выполняется сразу. По умолчанию следующий запускается через **60 секунд
после завершения** предыдущего, либо раньше по локальному Event. Это не строгий
таймер каждые 60 секунд по часам. При исключениях задержка растёт до 300 секунд;
при обычном возврате `busy/pending/current` такой backoff не включается. Внешний
timeout lane по умолчанию 930 секунд; внутренний timeout расчёта — 900 секунд.
Ожидание thread при cancellation может превысить эти интервалы. [CFG] [WORK] [LOOP] [THREAD]

Импорт коммитит добавленные продажи вместе с `added_rows`, завершение/ошибка
фиксируют revision. `process_import` держит shared SOURCE_LOCK на протяжении
обработки и вызывает wake **после освобождения** lock и проверки completed.
Периодический tick обнаруживает также частично записанные данные без Event:
сравнивает revision, сумму added_rows и максимальный batch ID с опубликованной
подписью. Failed-импорт не даёт успешный wake, но его сохранённые изменения могут
быть обнаружены polling. [IMPORT] [UNLOCK] [SOURCE] [REVISION] [SIG]

Наблюдаемая активность и начало стабильности сохраняются в новой singleton-таблице.
По умолчанию требуется 300 секунд неизменной наблюдаемой подписи плюс ограничение
по времени последней публикации. Под RFM_LOCK и SOURCE_LOCK состояние проверяется
повторно. HTTP создаёт batches файлов одного запроса заранее; FTP создаёт batch
отдельно после скачивания файла. Реализация не предполагает единственного общего
batch для всех независимых импортов. [OBS] [SIG] [BUILD] [UPLOAD] [FTP]

В каждом процессе свой Event и свой worker, однако RFM_LOCK/эксклюзивный SOURCE_LOCK
в одной PostgreSQL сериализуют расчёты; cleanup использует тот же RFM_LOCK. Потеря
Event не теряет сохранённые подписи. Проверенные пути не образуют нового lock-cycle:
background использует try-lock, import не ждёт RFM, удерживая shared SOURCE.
У category worker порядок SOURCE→heavy отличается от RFM heavy→SOURCE, но
неблокирующий RFM try-lock разрывает возможное ожидание. Утверждение не распространяется
на произвольный внешний SQL или код, не соблюдающий протокол locks/revision.
[SOURCE] [UNLOCK] [BUILD] [TICK] [CATLOCK] [TRACE]

Shutdown отменяет и ожидает TaskGroup, затем закрывает engine. Незавершённые DB
транзакции выходят через context manager с rollback; thread дожидается завершения,
а не оставляется работать после освобождения владения. Дополнительный mock-тест
реального `main.lifespan` подтвердил один старт задачи, ожидание её отмены и
`engine.dispose()`. Это не нагрузочный тест многопроцессного Uvicorn. [LIFE] [WORK] [THREAD]

**Вывод:** автоматический пересчёт после импортов действительно подключён; нужен
обычный lifespan, доступная schema30, память и свободные блокировки. Задержка не
ограничивается только 300 секундами и не является SLA. [CFG] [OBS] [BUILD] [WORK]

### 4.2. Retention и транзакционные гарантии

Снимок, все клиенты, active pointer и `cleanup_pending=True` коммитятся вместе.
Проверяются уникальность client_key и фактическое количество вставленных строк.
Cleanup вызывается после завершения этой транзакции и имеет собственный commit.
Ошибка расчёта не проходит до вызова cleanup. [PUBLISH] [TFAIL] [TSNAP]

Очиститель получает RFM_LOCK, блокирует строку active pointer `FOR UPDATE`, исключает
активный ID, сортирует остальных и оставляет первые три. DELETE дополнительно
исключает ID из `rfm_snapshot_state`. В существующей миграции active FK имеет
RESTRICT, клиентский FK — CASCADE; PK клиентов начинается со snapshot_id.
Логического пути удаления активного поколения не обнаружено. [CLEAN] [FKS] [TRETAIN]

Два cleaner не выбирают/удаляют поколения одновременно: второй вернёт busy.
Builder использует тот же lock, поэтому выбор жертв не устаревает из-за конкурентной
публикации соблюдающего протокол процесса. Порядок блокировок в этих путях совместим.
После удачной очистки максимум четыре поколения; при ошибке, busy и кратко между
публикацией и cleanup поколений может быть больше четырёх. Это не жёсткий инвариант
«count никогда не превышает 4». [BUILD] [PUBLISH] [CLEAN] [TCONCUR]

При исключении/отмене rollback не изменяет опубликованный active pointer;
`cleanup_pending` остаётся истинным, если cleanup не закоммитился. Следующий tick
или CLI `--cleanup` повторит работу. Если отмена/падение случились после commit,
данные и flag уже изменены атомарно; повторная попытка ничего лишнего не удаляет.
Отдельная проверка отменила задачу **после выполненного DELETE, до commit**:
остались 6 родителей/18 клиентов, активный ID и pending, lock освободился;
повторная очистка оставила 4 поколения. [CLEAN] [TICK] [CLI]

API чтения клиента выбирает active pointer, поколение и клиента одним SQL-запросом.
MVCC позволяет этому запросу завершиться на согласованной версии при смене active
и последующем удалении. Поиск ссылок в `backend/app` не выявил другого потребителя
истории поколений; внешние интеграции и ручные SQL-потребители не обследованы.
Исторические UUID и старые rollback-поколения после retention восстановить из этих
таблиц нельзя. [LOOKUP] [FKS] [CLEAN]

### 4.3. PostgreSQL, MVCC и дисковое пространство

**DELETE не обещает возврата места ОС.** Он создаёт мёртвые версии строк; стандартный
VACUUM делает место пригодным для повторного использования и очищает ссылки в
индексах, обычно не уплотняя файл таблицы. Иногда возможна обрезка пустого хвоста,
но это не гарантия уменьшения 11-ГБ файла до размера оставшихся клиентов. Размеры
`pg_total_relation_size` в cleanup измеряются до/после DELETE внутри транзакции;
их равенство ожидаемо и не означает ошибку CASCADE. [CLEAN] [PGVAC]

После успешной большой очистки следует проверить autovacuum/ANALYZE, статистику
мёртвых строк и длительные snapshots. Обычный VACUUM (при необходимости отдельно
согласованный VACUUM ANALYZE) предпочтителен как первый шаг обслуживания, но тоже
создаёт I/O-нагрузку. Ни VACUUM, ни VACUUM FULL приложение не выполняет. [CLEAN] [PGVAC]

Долгие транзакции/старый `backend_xmin`, replication slots и hot_standby_feedback
могут задерживать удаление старых версий. Строки, удалённые незакоммиченной cleanup
транзакцией, пока не подлежат окончательному освобождению. Один долгий SELECT не
обязан блокировать DELETE, но его snapshot может мешать возврату пространства.
Сам rebuild держит транзакцию во время SQL, Python scoring и вставок. [BUILD] [PUBLISH] [PGMVCC] [PGVAC]

DELETE берёт обычные DML-блокировки родителей/клиентов и row lock state; они не
равнозначны ACCESS EXCLUSIVE и обычно совместимы с простыми SELECT. Возможны
ожидания FK/строчных блокировок и конфликты с DDL/VACUUM FULL. Advisory RFM_LOCK
не блокирует произвольные отчёты автоматически; их влияние проявляется через
ресурсы и отдельный heavy_operation. Обычный VACUUM также может кратко запросить
усиленную блокировку для обрезки хвоста. [CLEAN] [FKS] [HEAVY] [PGLOCK] [PGVAC]

Большой CASCADE генерирует WAL, dirty pages, нагрузку на checkpoints, архивирование
и реплики. Повторные откаты усугубляют запись, не уменьшая backlog. Нельзя вывести
нужный свободный объём из общего размера БД 19 ГБ: неизвестны свободные FS,
расположение pg_wal/архива, checkpoint/full-page-image эффект, слоты и lag.
До запуска нужны измерения и резерв для новых снимков, WAL и временных файлов.
Массовый DELETE нельзя считать аварийным способом немедленно освободить диск.
[CLEAN] [PUBLISH] [PGWAL]

REINDEX не требуется только потому, что выполнен DELETE. Решение принимается после
VACUUM/ANALYZE и оценки фактического bloat/планов/размеров индексов. Обычный REINDEX
блокирует записи; CONCURRENTLY уменьшает блокировки, но требует дополнительного
места, выполняет несколько проходов и может ждать транзакции. [PGREINDEX] [FKS]

**VACUUM FULL сейчас не рекомендован:** это переписывание таблицы с ACCESS EXCLUSIVE
и дополнительной копией, а также расходами на перестроение индексов и WAL. Нельзя
рассчитывать свободное место как ровно «ещё 19 ГБ» либо как размер только оставшихся
четырёх поколений. Нужна отдельная оценка heap/TOAST/indexes, файловых систем и окна
недоступности. Сам аудит такие операции не выполнял. [PGVAC] [PGVACSQL] [FKS]

### 4.4. Миграция 29→30 и совместимость

`upgrade()` создаёт одну пустую `rfm_refresh_state` с singleton PK/CHECK, JSON,
timestamp и boolean. Он не меняет существующие RFM-таблицы/FK, не читает sales,
не содержит UPDATE/DELETE/backfill. **Оговорка:** сам Alembic закономерно обновляет
служебный `alembic_version`; утверждение «вообще ни одного UPDATE» было бы неверным.
Business/source-таблицы миграция не изменяет. [MIG] [TMIG]

Повторный `launcher --migrate --expected-revision 20261116_30` на версии30 не вызывает
upgrade повторно, а проверяет схему. Alembic также ориентируется на recorded revision.
Само тело `upgrade()` не идемпотентный CREATE IF NOT EXISTS: прямой повтор вызовет
ошибку. Созданная вручную таблица при версии29 не исправляется автоматически.
Concurrent schema jobs сериализуются SCHEMA_LOCK. [MIG] [LAUNCH] [TMIG]

DDL выполняется PostgreSQL/Alembic транзакционно. Но postflight launcher идёт
**после** завершения отдельного процесса Alembic: ошибка postflight не означает
автоматического отката уже закоммиченной миграции. При сбое надо выяснить реальные
version/table/constraints до повтора, не применять вслепую `stamp`. [LAUNCH] [PREFLIGHT]

`downgrade()` удаляет только новую служебную таблицу; он сохраняет sales, импортную
историю и существующие RFM-поколения, но теряет debounce/pending state. Допустим
после остановки всех приложений версии30 и проверки, что обратный переход нужен.
Уже удалённые retention поколения downgrade не восстанавливает. [MIG] [CLEAN]

SQL-модели старого приложения не нуждаются в новой таблице, однако его checked
startup откажется работать на версии30. Уже работающий старый процесс может читать
прежние таблицы, но смешанный запуск старых и новых builders не проверен и не
гарантирует новую retention-политику: старый builder не записывает cleanup intent.
Рекомендуется согласованная остановка/замена всех экземпляров. [OLDLAUNCH] [OLDPUBLISH] [TARGET] [PUBLISH]

### 4.5. Производительность, индексы и отчёты

Определение необходимости расчёта не сканирует sales/sale_items: читаются активный
снимок, source_revision и два агрегата ImportBatch (источник и активность). Эти
агрегаты **могут полностью просматривать import_batches**: индекс status не
превращает SUM по всей истории в O(1). Следует измерить объём этой таблицы; обещать
отсутствие всех full scans нельзя. [SIG] [OBS] [ENT]

На локальной синтетической БД устойчивый current tick после инициализации дал
**12 SQL-выполнений: 8 SELECT + 4 SET**, без запросов population из sales/sale_items.
Это два коротких transaction scope (idle cleanup + preflight); число не включает
протокольные BEGIN/COMMIT, pool pre-ping, служебные действия драйвера и серверные
FK-trigger запросы. При изменении подписи добавляется UPDATE; первый tick может
создать singleton. Это замер маленькой фикстуры, не production latency. [TICK] [OBS] [CLEAN] [DB]

PK `rfm_snapshot_clients(snapshot_id, client_key)` пригоден для CASCADE по
snapshot_id и активного lookup. PK singleton/state/snapshot используются для
точечных поисков. Исторический индекс `lower(trim(client)), sale_date` и индекс
sales.sale_date существуют в коде, но реальный выбор planner не проверен через
production EXPLAIN. Сортировка нескольких сотен snapshot-заголовков не равна
сканированию миллионов клиентских строк. [FKS] [LOOKUP] [IDX] [ENT] [CLEAN]

Сам **пересчёт** тяжёлый: два агрегирующих SELECT из sales для непустой выборки —
за период и по всей истории до конца периода для first_purchase. Список клиентов
и DISTINCT-массивы дат загружаются полностью; затем Python enrich строит score-массивы.
`include_products=False` исключает JOIN sale_items из исполняемой population-query.
Это прежний алгоритм, его стоимость оптимизация запуска не устраняет. [ROWS] [SCORE] [BUILD]

Вставки разбиваются на порции по 1000 клиентов, но все порции находятся **в одной
транзакции**. Для 47 494 клиентов это 48 вызовов вставки порций, плюс validation
COUNT и публикация; драйвер может разбить SQL дополнительно. Это не потоковая
генерация и не commit каждых 1000 строк. RFM_LOCK и SOURCE_LOCK держатся до конца
публикации, включая время Python thread. После commit SOURCE освобождён; cleanup
в отдельной транзакции удерживает RFM_LOCK и state row, но не SOURCE_LOCK.
[PUBLISH] [BUILD] [THREAD] [CLEAN]

Background build вместе с его post-publication cleanup находится внутри
`heavy_operation`. Пока этот участок работает, POST товарной аналитики в том же
контейнере/общей FS может получить 503 после 10 секунд ожидания; лимит очереди —8.
Первичная очистка способна продлить это окно уже после успешной публикации.
Повторная cleanup в начале tick, напротив, идёт вне heavy_operation, поэтому
может конкурировать с отчётами за I/O. [TICK] [PUBLISH] [MEM] [HEAVY] [HTTPHEAVY]

Обычные SELECT отчётов напрямую не ждут advisory lock; live RFM report также
вычисляет собственные данные. Это не означает отсутствия влияния: конкуренция
CPU/RAM/I/O/пула и задержка импортов на SOURCE_LOCK остаются. Между отдельными
контейнерами flock не общий, но PostgreSQL RFM_LOCK общий при одной БД.
У foreground CLI нет этого heavy_operation и фонового 900-секундного timeout
внутри `rebuild_snapshot`; его не следует запускать параллельно штатной нагрузке
без отдельного окна. [LIVE] [HEAVY] [DB] [BUILD] [CLI]

### 4.6. Тесты: что покрыто и что не доказано

Все три запрошенных RFM-файла и `test_rfm.py` выполнены на этом коммите. Покрыты
coalescing, позднее изменение источника, crash-like restart с потерей Event,
отказ/отмена расчёта, смена active, четыре поколения, защита старого active, CASCADE,
ошибка cleanup, concurrent cleaners/builders и отдельные Python-процессы.
[TSNAP] [THTTP] [TCOALESCE] [TRETAIN] [TRETRY] [TCONCUR] [TFAIL] [TRACE] [TRECHECK]

Миграционный тест реально проверяет upgrade, пустую новую таблицу, CASCADE,
downgrade, два вызова migration launcher и отказ при отсутствии CHECK. Тесты
launcher подтверждают обычный preflight/exec и явный migrate. Исторические native
bridge29-тесты работают с закреплённой исторической версией backend. [TMIG] [TSCHEMA] [THIST]

Ограничения: маленькая фикстура содержит семь продаж и три активных RFM-клиента;
окно ожидания ускоряется искусственным изменением timestamps. Это не измерение
396 поколений / миллионов клиентов / 19 ГБ и не реальная серия FTP с долгими
сетевыми паузами. Отдельные процессы выполняют штатные операции; SIGKILL в момент
DB commit, потеря сети и multi-host clock skew не тестировались. Ни старое приложение
с bridge30, ни реальные production flags/resources/DDL не проверялись. [TDB] [TCOALESCE] [TCONCUR]

## 5. Фактически выполненные проверки этого аудита

Локальная PostgreSQL **16.15**, `127.0.0.1:5432`, базы `rfm_test` и
`import_control_test`; fixtures используют отдельные временные schemas и удаляют
только их. Production URL не использовался. Это разрешено отдельным ответом
пользователя; ограничения на production сохранены. [TDB] [TPG]

### Основной запуск — 48 passed, 25 skipped, 47,39 секунды

```text
backend/tests/test_rfm.py
backend/tests/test_rfm_snapshot.py
backend/tests/test_rfm_retention.py
backend/tests/test_background_maintenance.py
backend/tests/test_schema25_startup.py
backend/tests/test_updater_schema29.py::test_native_schema29_payload_preserves_notifications_and_never_fills
backend/tests/test_updater_schema29.py::test_native_previous_code_with_readonly_bridge29_starts_maintenance
```

Запуск: `python -m pytest -p no:cacheprovider <файлы выше> -q -rs`,
`PYTHONDONTWRITEBYTECODE=1`, `PYTHONPATH=backend`; оба opt-in test URL заданы явно
на localhost. `SCHEMA25_TEST_DATABASE_URL` исключён из окружения.
Все RFM-тесты выполнены; 25 skips —21 старый native schema25-сценарий без отдельной
`analytics_shadow_test` и 4 opt-in Compose-теста. Их успешное прохождение не заявляется.
Текущий лог: `/tmp/rfm-audit-tests.log`. [TSCHEMA] [TPG]

### Дополнительные независимые probes — 4 passed, 6,16 секунды

Временный файл `/tmp/test_rfm_audit_probes.py`, вне репозитория; запуск
`PYTHONPATH=backend:backend/tests python -m pytest -p no:cacheprovider /tmp/test_rfm_audit_probes.py -q -s`.
Он использует ту же локальную RFM-фикстуру, отдельные schemas и monkeypatch/event hooks.
Код приложения не редактируется. Лог: `/tmp/rfm-audit-probes.log`.

| Проверка | Реально наблюдавшийся результат | Проверяемый путь |
|---|---|---|
| Отмена после SQL DELETE до commit | rollback: 6 snapshots /18 clients; active сохранён; pending=true; lock свободен; retry оставил 4 snapshots | [CLEAN] |
| Ошибка DELETE при актуальном RFM | periodic=`idle/current/error_code=None`; pending=true и 6 snapshots | [CLEAN] [TICK] [LOOP] |
| Холостой актуальный tick | 12 выполнений SQL: 8 SELECT +4 SET; без population-запроса sales | [SIG] [OBS] [TICK] |
| Реальный lifespan с mock worker/engine | ровно один start; shutdown дождался stop; dispose вызван один раз | [LIFE] |

Протоколы и temporary probe доступны в текущей рабочей среде, но не входят в
аудируемый коммит. Это воспроизведение механизмов, а не load test production.
Полный unrelated backend-набор в этом аудите не запускался; предыдущие его
результаты не выдаются за результаты этой проверки.

## 6. Рекомендации до production

1. На сопоставимой копии проверить **первую** очистку и повторный обычный цикл,
   зафиксировать elapsed/WAL/RSS/temp files/lag/остаток FS и влияние на отчёты.
   Критерий: cleanup укладывается с запасом в лимиты и освобождает pending без
   повторяющихся rollback. При провале — остановить внедрение и согласовать
   изменение механизма очистки, не увеличивать лимит вслепую. [CLEAN] [TICK]
2. Согласовать мониторинг `cleanup_pending`, числа поколений, возраста active,
   длительности/ошибок расчёта и очистки. Отдельно проверять фактическое обновление
   worker heartbeat, а не только HTTP health. [STATUS] [CLEAN] [LOOP] [LIFE]
3. Проверить реальные FK CASCADE/RESTRICT, PK/index validity, revision29,
   autovacuum, долгие transactions/replication slots и свободное место на FS БД,
   pg_wal, archive/temp. Не делать полный COUNT 15 млн клиентов в частом мониторинге;
   хранить разницу между оценкой из metadata и фактической проверкой. [FKS] [CLEAN] [PGVAC]
4. Выбрать окно с ограниченной аналитической нагрузкой и завершёнными импортами;
   известить о возможных 503 товарной аналитики и ожидании импорта. Проверить
   таймауты штатного graceful shutdown и синхронизацию часов backend. [HEAVY] [HTTPHEAVY] [THREAD] [OBS]
5. Проверить backup/PITR и сохранённый image/commit версии29. Отдельно подтвердить
   допустимость безвозвратного удаления поколений старше трёх предыдущих и
   автоматического retry при рестарте с pending. [CLEAN] [MIG] [TICK]

## 7. Пошаговый безопасный план миграции

**Это план будущих согласованных действий оператора, не выполненные production-команды.**
Миграция и запуск новой версии — разные этапы: тяжёлая очистка не является частью DDL.
[MIG] [LIFE] [TICK]

1. Закрыть условия C1–C3. Зафиксировать image digest/коммит06d0ca4, текущие schema29,
   active ID, число поколений и источник backup. Сохранить измерения FS/WAL/replica.
   Проверить доступность восстановления, а не только факт создания backup.
   [MIG] [CLEAN] [TARGET]
2. Завершить импорты; остановить **все** старые backend workers и отдельные CLI jobs
   в согласованном окне. Не оставлять смешанные старые/новые writers. Не изменять
   checksum исторического updater29 и не запускать его как updater30. [UNLOCK] [PIN] [OLDPUBLISH]
3. В одноразовом job нового image, с нужными доступами и с выключенными
   analytics_signals/automation flags согласно launcher, выполнить только явный
   `python -B start_backend.py --migrate --expected-revision 20261116_30`.
   Нормальный startup этот шаг не заменяет. SCHEMA_LOCK и bounded PGOPTIONS заданы
   launcher; deliberate overrides должны быть отдельно проверены. [TARGET] [LAUNCH]
4. Отдельным `--check-only --expected-revision 20261116_30` подтвердить схему и
   ограничения. Проверить пустоту новой service-state таблицы до старта app,
   неизменность active ID и заголовков снимков. Не путать ошибку postflight с
   гарантированным rollback DDL; при ошибке сначала проверить фактическую revision.
   [MIG] [PREFLIGHT] [LAUNCH]
5. Сначала запустить один экземпляр новой версии обычным launcher, с lifespan on.
   Наблюдать worker, ожидание стабильности, затем первую публикацию и cleanup.
   Не вызывать CLI rebuild просто как health-check: он запускает тяжёлый расчёт
   и последующую очистку. [WORK] [TICK] [CLI]
6. После первой успешной cleanup убедиться: новый active читается, число поколений
   ≤4, pending=false, ресурсы/lag в согласованных пределах. При повторном timeout,
   низком диске или длительном pending остановить новые workers/CLI и перейти к
   диагностике/rollback, не оставлять бесконечные попытки. [CLEAN] [LOOKUP] [LOOP]
7. Только затем запускать остальные экземпляры и возвращать обычную нагрузку.
   Проверить следующую штатную серию импортов и отдельный импорт, а также
   autovacuum/ANALYZE после удаления. Не обещать мгновенного уменьшения файлов БД.
   [SOURCE] [OBS] [TCONCUR] [PGVAC]

## 8. План отката

1. Остановить все workers новой версии и ручные rebuild/cleanup jobs. Дождаться
   завершения/отмены DB-транзакций и освобождения locks; проверить сохранённый
   active ID. Если cleanup не закоммитился, его удаления откатятся; если коммит
   состоялся, старые поколения уже удалены. [LIFE] [PUBLISH] [CLEAN]
2. Не просто перезапускать прежний image на schema30: старый launcher откажет.
   Предпочтительный проверяемый путь полного возврата — остановленное приложение,
   контролируемый downgrade **только 30→29** средствами новой migration tree,
   затем schema29 preflight и запуск сохранённого старого image. Вне этого плана
   команды downgrade не выполнялись на production. [OLDLAUNCH] [MIG] [PREFLIGHT]
3. Перед downgrade подтвердить отсутствие работающего кода30 и согласовать потерю
   `rfm_refresh_state`. Для штатного Alembic это цель `20261114_29`; не откатывать
   ниже неё. Эта операция удалит только новую service-state таблицу, но сама по
   себе не отменит успешно опубликованные/удалённые snapshots. [MIG] [PUBLISH] [CLEAN]
4. Альтернатива временного maintenance — новый проверенный launcher как read-only
   bridge со старым app, `--rollback --expected-revision 20261116_30`; по коду этот
   режим отключает lifespan. **Комбинация old app + bridge30 не отрепетирована в
   данном аудите**, поэтому не считать её готовым production-планом без отдельного
   теста. Проверенные bridge29-тесты не заменяют его. [LAUNCH] [PREFLIGHT] [THIST]
5. Продажи/история импортов сохраняются этими RFM-операциями. Для восстановления
   уже удалённых RFM-поколений потребуется отдельное восстановление из backup/PITR
   в изолированное место с дальнейшим согласованным переносом; откат всей живой
   базы вслепую может потерять новые продажи. Старое приложение снова не имеет
   новой политики retention, поэтому следить за возобновлением роста snapshots.
   [MIG] [FKS] [CLEAN] [OLDPUBLISH]

## 9. Прямые ответы

- **Можно ли безопасно выполнить миграцию 29→30?** Да, условно: она строго
  аддитивна для прикладных таблиц и проверена локально; нужны подтверждённая
  исходная29, backup, остановка/координация экземпляров и checked migration job.
  Это не подтверждение ресурсов production. [MIG] [LAUNCH] [TMIG]
- **Можно ли запустить новую версию без потери существующих данных?** Продажи,
  позиции и импортная история не удаляются этой реализацией; активный снимок
  защищён. Но обещание сохранить **все** существующие данные неверно: после
  публикации автоматически удалятся старые RFM-поколения сверх retention.
  Потребность сохранить их необходимо согласовать заранее. [FKS] [PUBLISH] [CLEAN]
- **Будет ли автоматически работать пересчёт RFM?** Да, при обычном lifespan,
  schema30 и доступных ресурсах/locks, после окна стабильности. В rollback mode
  и при постоянно изменяющемся источнике такой гарантии своевременности нет.
  [WORK] [LAUNCH] [OBS] [BUILD]
- **Будет ли автоматически работать очистка старых снимков?** Да: после успешной
  публикации и как retry сохранённого pending, в том числе сразу после рестарта.
  Завершение первой большой очистки не гарантировано без проверки объёма и
  300-секундного лимита; при ошибке новый active сохраняется. [CLEAN] [TICK] [LOOP]
- **Какие риски остаются при БД около 19 ГБ?** WAL/диск/репликация, откаты большой
  очистки без прогресса, MVCC и задержанный vacuum, RAM/temporary I/O при расчёте,
  ожидание импортов, 503 тяжёлых отчётов, несовместимость старого startup с30 и
  необходимость восстановить удалённую историю только из backup. Сам размер19 ГБ
  не доказывает ни безопасность, ни нехватку ресурсов. [CLEAN] [ROWS] [HEAVY]
  [OLDLAUNCH] [PGVAC] [PGWAL]

[LIFE]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/main.py#L15-L39 "backend/app/main.py:15–39"
[WORK]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/background_workers.py#L74-L107 "backend/app/services/background_workers.py:74–107"
[LOOP]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/background_workers.py#L15-L71 "backend/app/services/background_workers.py:15–71"
[CFG]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/config.py#L16-L24 "backend/app/config.py:16–24"
[BUILD]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm_snapshot.py#L89-L160 "backend/app/services/rfm_snapshot.py:89–160"
[PUBLISH]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm_snapshot.py#L161-L227 "backend/app/services/rfm_snapshot.py:161–227"
[SIG]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm_snapshot.py#L230-L277 "backend/app/services/rfm_snapshot.py:230–277"
[TICK]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm_snapshot.py#L280-L313 "backend/app/services/rfm_snapshot.py:280–313"
[STATUS]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm_snapshot.py#L316-L341 "backend/app/services/rfm_snapshot.py:316–341"
[LOOKUP]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm_snapshot.py#L344-L369 "backend/app/services/rfm_snapshot.py:344–369"
[OBS]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm_snapshot.py#L372-L420 "backend/app/services/rfm_snapshot.py:372–420"
[CLEAN]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm_snapshot.py#L423-L507 "backend/app/services/rfm_snapshot.py:423–507"
[FKS]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/alembic/versions/20261015_19_rfm_snapshots.py#L11-L37 "backend/alembic/versions/20261015_19_rfm_snapshots.py:11–37"
[MODEL]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/models/rfm.py#L9-L56 "backend/app/models/rfm.py:9–56"
[MIG]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/alembic/versions/20261116_30_rfm_refresh_state.py#L1-L23 "backend/alembic/versions/20261116_30_rfm_refresh_state.py:1–23"
[LAUNCH]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/start_backend.py#L539-L600 "backend/start_backend.py:539–600"
[PREFLIGHT]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/start_backend.py#L453-L500 "backend/start_backend.py:453–500"
[TARGET]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/start_backend.py#L16-L38 "backend/start_backend.py:16–38"
[IMPORT]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/imports.py#L26-L80 "backend/app/services/imports.py:26–80"
[UNLOCK]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/imports.py#L108-L126 "backend/app/services/imports.py:108–126"
[UPLOAD]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/routers/imports.py#L24-L41 "backend/app/routers/imports.py:24–41"
[FTP]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/ftp_autoload.py#L145-L178 "backend/app/services/ftp_autoload.py:145–178"
[SOURCE]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/source_control.py#L7-L59 "backend/app/services/source_control.py:7–59"
[REVISION]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/sales_revision.py#L22-L28 "backend/app/services/sales_revision.py:22–28"
[ROWS]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm_data.py#L9-L50 "backend/app/services/rfm_data.py:9–50"
[SCORE]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/rfm.py#L76-L86 "backend/app/services/rfm.py:76–86"
[MEM]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/product_analytics_runtime.py#L14-L74 "backend/app/services/product_analytics_runtime.py:14–74"
[HEAVY]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/product_analytics_runtime.py#L87-L148 "backend/app/services/product_analytics_runtime.py:87–148"
[THREAD]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/async_resources.py#L6-L20 "backend/app/services/async_resources.py:6–20"
[HTTPHEAVY]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/routers/product_analytics.py#L48-L57 "backend/app/routers/product_analytics.py:48–57"
[LIVE]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/routers/rfm_report.py#L19-L52 "backend/app/routers/rfm_report.py:19–52"
[CATLOCK]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/services/category_seasonality_snapshot.py#L410-L472 "backend/app/services/category_seasonality_snapshot.py:410–472"
[IDX]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/alembic/versions/20261015_20_rfm_client_lookup_index.py#L12-L18 "backend/alembic/versions/20261015_20_rfm_client_lookup_index.py:12–18"
[ENT]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/models/entities.py#L7-L37 "backend/app/models/entities.py:7–37"
[DB]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/app/database.py#L1-L7 "backend/app/database.py:1–7"
[CLI]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/scripts/rebuild_rfm_snapshot.py#L12-L36 "backend/scripts/rebuild_rfm_snapshot.py:12–36"
[PIN]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/tools/prepare_schema29_updater.py#L13-L19 "tools/prepare_schema29_updater.py:13–19"
[DOCKER]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/Dockerfile#L11-L13 "backend/Dockerfile:11–13"
[TCOALESCE]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_retention.py#L26-L97 "backend/tests/test_rfm_retention.py:26–97"
[TRETAIN]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_retention.py#L100-L147 "backend/tests/test_rfm_retention.py:100–147"
[TRETRY]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_retention.py#L150-L202 "backend/tests/test_rfm_retention.py:150–202"
[TCONCUR]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_retention.py#L205-L290 "backend/tests/test_rfm_retention.py:205–290"
[TFAIL]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_retention.py#L293-L323 "backend/tests/test_rfm_retention.py:293–323"
[TMIG]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_retention.py#L326-L367 "backend/tests/test_rfm_retention.py:326–367"
[TRECHECK]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_retention.py#L370-L397 "backend/tests/test_rfm_retention.py:370–397"
[TRACE]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_background_maintenance.py#L250-L352 "backend/tests/test_background_maintenance.py:250–352"
[TLOOP]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_background_maintenance.py#L30-L110 "backend/tests/test_background_maintenance.py:30–110"
[TDB]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_snapshot.py#L39-L85 "backend/tests/test_rfm_snapshot.py:39–85"
[TSNAP]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_snapshot.py#L88-L175 "backend/tests/test_rfm_snapshot.py:88–175"
[THTTP]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_rfm_snapshot.py#L178-L283 "backend/tests/test_rfm_snapshot.py:178–283"
[TSCHEMA]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_schema25_startup.py#L36-L146 "backend/tests/test_schema25_startup.py:36–146"
[THIST]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_updater_schema29.py#L281-L430 "backend/tests/test_updater_schema29.py:281–430"
[TPG]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/06d0ca4e33b6b13bb796fc2890c1dcd85a91ca6a/backend/tests/test_import_control.py#L37-L85 "backend/tests/test_import_control.py:37–85"

[OLDLAUNCH]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/7feafc3/backend/start_backend.py#L16-L51 "Предыдущий launcher: поддерживаемые revisions и отказ неизвестной версии"
[OLDPUBLISH]: https://github.com/kasherehauwa01-sudo/sales-journal/blob/7feafc3/backend/app/services/rfm_snapshot.py#L191-L208 "Прежняя публикация без cleanup intent"
[PGVAC]: https://www.postgresql.org/docs/16/routine-vacuuming.html "PostgreSQL 16: Routine Vacuuming"
[PGMVCC]: https://www.postgresql.org/docs/16/mvcc-intro.html "PostgreSQL 16: MVCC"
[PGLOCK]: https://www.postgresql.org/docs/16/explicit-locking.html "PostgreSQL 16: Explicit Locking"
[PGWAL]: https://www.postgresql.org/docs/16/wal-intro.html "PostgreSQL 16: Write-Ahead Logging"
[PGREINDEX]: https://www.postgresql.org/docs/16/sql-reindex.html "PostgreSQL 16: REINDEX"
[PGVACSQL]: https://www.postgresql.org/docs/16/sql-vacuum.html "PostgreSQL 16: VACUUM/FULL"

## Дополнение: устранение C1–C3 в production hardening

Исторические выводы выше относятся к `06d0ca4`. Новая реализация в
`feat/rfm-production-hardening` проверяется отдельно и не объявляет старые тесты
доказательством нового кода.

| Замечание | Изменение | Доказательства и границы |
|---|---|---|
| C1: большой DELETE/CASCADE | Ограниченный DELETE клиентов, отдельный commit каждого пакета, необратимый retiring_at, CASCADE только пустого заголовка | [retention](../backend/app/services/rfm_retention.py), [PostgreSQL тесты](../backend/tests/test_rfm_hardening.py), [замеры до 1 млн строк](rfm_hardening_benchmark_results.json) |
| C2: cleanup error скрывался за publication current | Сохраняемые ошибка, попытки, deadline/backoff; отдельные publication_status/cleanup_status, health 503; локальный сигнал при невозможности записать саму ошибку | [health](../backend/app/main.py), [worker](../backend/app/services/background_workers.py), [схема 31](../backend/alembic/versions/20261217_31_rfm_retention_hardening.py) |
| C3: launcher29 несовместим со схемой30 | Явный checksum-guarded job 29→30→31 и 31→30→29, stopped-runtime/DB guards, прежний launcher проверяется после downgrade | [release tool](../tools/rfm_schema_release.py), [release tests](../backend/tests/test_rfm_schema_release.py); обязательное исключительное maintenance window |

Актуальный вердикт **READY WITH CONDITIONS**, фактические результаты тестов,
WAL/RAM, остаточные риски 19 ГБ, план выпуска и отката — в
[rfm_production_hardening_report.md](rfm_production_hardening_report.md).
Полноразмерная production-копия и реальные диск/реплики в этой работе не проверялись.
