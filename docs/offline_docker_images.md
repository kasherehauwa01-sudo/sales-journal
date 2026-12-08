# Ручная сборка Docker-образов без доступа к production

Workflow `Build offline Sales Journal images` собирает backend и frontend на отдельных GitHub-hosted runners Ubuntu 24.04 для `linux/amd64`. Он не подключается к VPS, не запускает миграции, не вызывает Compose, не публикует образы в реестр и не удаляет существующие образы. Production Compose, Dockerfile, зависимости и бизнес-логика не изменены.

Версия приложения по умолчанию: `7ebd3438f3c8c9e1fcc0e819b4d33430e0fdfb32` (PR #201). PDF удалён именно этим коммитом; Excel сохранён. SHA приложения и SHA инструментов сборки записываются отдельно: PR #201 ещё не содержит нового workflow и `.dockerignore`.

## Запуск

1. Сначала слить PR с этим workflow в `main`: GitHub показывает `workflow_dispatch`, когда файл есть в default branch.
2. Actions → **Build offline Sales Journal images** → **Run workflow** → branch **main**.
3. В `source_sha` оставить полный SHA выше или указать полный 40-символьный SHA другого коммита main после PR #201. Ветки, теги, короткие SHA, коммиты до удаления PDF и коммиты вне истории main отклоняются.
4. Дождаться успешного завершения **обоих** заданий. Если одно упало, комплект неполный.

Альтернатива через GitHub CLI:

```bash
gh workflow run offline-images.yml --repo kasherehauwa01-sudo/sales-journal --ref main \
  -f source_sha=7ebd3438f3c8c9e1fcc0e819b4d33430e0fdfb32
gh run list --repo kasherehauwa01-sudo/sales-journal --workflow offline-images.yml --limit 5
```

Сборка использует только файлы выбранного Git-коммита, экспортированные через `git archive`. Проверенные allowlist `.dockerignore` берутся из версии workflow и накладываются на каждый контекст. Символические ссылки и Dockerfile-specific ignore отклоняются. Исключаются `.env`, Git, ключи, базы, дампы, архивы, локальные зависимости и временные файлы. Синтетические секреты проверяются настоящим Docker COPY перед сборкой. Production env/secrets не передаются ни build args, ни контейнерам. Frontend собирается с `VITE_BASE_PATH=/vr/sales/`.

Backend smoke выполняется без сети и без lifespan приложения: проверяет отсутствие PDF/Playwright/Chromium, наличие API и Excel-маршрутов, чтение/запись XLSX и UID 10001. Frontend запускается только в изолированном CI-контейнере без опубликованных портов: проверяются health, nginx и пути ресурсов. Это не заменяет проверку бизнес-отчётов с данными.

## Скачать и проверить

В успешном запуске есть два артефакта:

- `sales-backend-<полный SHA>-linux-amd64-<run_id>-<attempt>`;
- `sales-frontend-<полный SHA>-linux-amd64-<run_id>-<attempt>`.

Срок хранения — 7 дней. Каждый содержит только `sales-<component>-<SHA>-linux-amd64.tar.gz`, `receipt.json`, `SHA256SUMS`. Внешний ZIP GitHub нужно распаковать. Хранить backend и frontend в разных каталогах, чтобы не перезаписать одноимённые receipt/checksum-файлы.

```bash
# Заменить 123456789 идентификатором успешного запуска.
gh run download 123456789 --repo kasherehauwa01-sudo/sales-journal --dir ./offline-images
# CLI создаёт отдельный подкаталог для каждого артефакта.
cd ./offline-images/sales-backend-<SHA>-linux-amd64-<run_id>-<attempt>
sha256sum -c SHA256SUMS
gzip -t sales-backend-<SHA>-linux-amd64.tar.gz
cat receipt.json
```

Повторить проверку в каталоге frontend. Убедиться, что `source_sha` одинаков и соответствует выбранной версии, `build_tooling_sha` — проверенной версии workflow, `platform` — `linux/amd64`. Не загружать образы при ошибке контрольной суммы. SHA256 обнаруживает повреждение, но не заменяет доверие к исходному GitHub run.

## Последующая ручная загрузка (не deployment)

Команды ниже — инструкция оператору; workflow их на VPS не выполняет. Перед загрузкой проверить архитектуру сервера (`uname -m`, ожидается x86_64), свободный диск, RAM (`free -h`) и Docker storage driver:

```bash
docker info --format '{{.Driver}} {{.DockerRootDir}}'
df -h /var/lib/docker . # Если DockerRootDir другой, подставить его путь.
```

После проверки обоих комплектов загружать последовательно, не распаковывая большой tar на диск:

```bash
set -o pipefail
gzip -dc sales-backend-<SHA>-linux-amd64.tar.gz | docker load
# Затем аналогично frontend из его каталога.
docker image inspect sales-backend:<SHA>-run<run_id>-<attempt> --format '{{.Id}}'
```

Image ID должен совпасть с `receipt.json`. Теги содержат SHA, run ID и attempt, поэтому загрузка нового запуска не перезаписывает рабочие теги backend PR #200 / frontend PR #199. `docker load` не обновляет работающие контейнеры. Переключение контейнеров — отдельная операция, не входит в эту задачу. Не запускать на VPS `docker build`, `compose build`, миграции, `prune` или удаление старых образов.

## Размер и место на диске

До первого успешного Actions run размеры **оценочные**, а не измеренные: backend примерно 250–450 МБ (gzip 80–180 МБ), frontend 60–100 МБ (gzip 20–40 МБ). Фактические размеры зависят от базовых образов и зависимостей. В каждом `receipt.json` и Actions Summary будут точные `image_size_bytes`, `archive_bytes`, `uncompressed_docker_save_bytes`.

Для обычного overlay2 перед загрузкой резервировать как минимум сумму размеров gzip-архивов, распакованных docker-save потоков и образов из двух receipt плюс 1 GiB запаса для работающей системы. Ориентир — **2–3 GiB дополнительного свободного места**; это не гарантия пикового расхода. Учитывать также внешний ZIP, если он сохранён рядом, и Docker data-root на отдельном разделе. При vfs/containerd snapshotter, больших слоях или активной записи PostgreSQL расход может быть выше; пересчитать по фактическим receipt и storage driver. Старые образы остаются на диске.

6,2 ГБ свободного места на VPS предположительно достаточно для этих оценок, но загрузку разрешать только после измерения артефактов и текущего свободного места. 3,7 GiB RAM не означает столько же доступной памяти: загружать последовательно в период низкой нагрузки. Сборку на VPS не выполнять.

## Риски и границы

- Репозиторий публичный: Actions-артефакты не следует считать конфиденциальными. Они содержат приложение, но не должны содержать секреты или production-конфигурацию. Реестр не используется. Если секрет уже зашит в исходный код, ignore не может это исправить: требуется отдельное устранение утечки.
- GitHub Actions закреплены полными SHA; базовые Docker-теги и разрешение зависимостей в существующих Dockerfile сохранены. Повторная сборка одного source SHA не гарантирует идентичный image ID. Использовать SHA256, receipt и уникальные теги конкретного запуска.
- Allowlist может потребовать расширения при появлении новых runtime-ресурсов. Smoke проверяет критичные файлы и маршруты, но не все сценарии приложения.
- Архитектура только amd64. Прерывание/неуспех одного job не даёт готового комплекта. Повторять ручной запуск, а не смешивать разные версии.
- Workflow не выполняет deployment автоматически ни при push, ни при PR, ни после сборки. Оба новых образа должны впоследствии рассматриваться как один комплект версии PR #201.

Локальные проверки инструментов:

```bash
python3 -m unittest discover -s tests/offline-images -v
bash -n tools/offline-images/build.sh tools/offline-images/check-context.sh
actionlint .github/workflows/offline-images.yml
```
