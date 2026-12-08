#!/usr/bin/env bash
# Exercise Docker's own .dockerignore matcher, without executing application code.
set -euo pipefail
context=$(realpath "${1:?context}")
component=${2:?component}
case "$component" in backend) source_dir=app;; frontend) source_dir=src;; *) exit 2;; esac
probe=$(mktemp -d)
trap 'rm -rf -- "$probe"' EXIT
cp -a "$context" "$probe/context"
for path in .env .env.production local.env .npmrc .git/config .aws/credentials \
    backups/production.sql data/production.db tmp/token.txt .venv/token \
    node_modules/token dist/token \
    "$source_dir/deep/secrets.json" "$source_dir/deep/credentials.json" "$source_dir/.env" "$source_dir/deep/.env.production" "$source_dir/deep/db.sqlite3" \
    "$source_dir/deep/backup.sql" "$source_dir/secrets/token" "$source_dir/deep/private.pem" \
    "$source_dir/deep/archive.tar.gz" "$source_dir/deep/.git/config" \
    "$source_dir/deep/__pycache__/secret.pyc" "$source_dir/deep/docker-compose.override.yml"; do
  mkdir -p "$(dirname "$probe/context/$path")"
  printf 'OFFLINE_IMAGE_EXCLUSION_CANARY\n' > "$probe/context/$path"
done
printf 'FROM scratch\nCOPY . /\n' > "$probe/ContextProbe"
docker buildx build --file "$probe/ContextProbe" --output "type=local,dest=$probe/export" "$probe/context"
if grep -R -l 'OFFLINE_IMAGE_EXCLUSION_CANARY' "$probe/export"; then
  echo 'Sensitive/local file entered the Docker context' >&2
  exit 1
fi
test -f "$probe/export/Dockerfile"
if [[ "$component" == backend ]]; then
  for path in requirements.txt start_backend.py alembic.ini app/main.py; do test -f "$probe/export/$path"; done
  test -d "$probe/export/alembic/versions"
  test -d "$probe/export/scripts"
else
  for path in package.json package-lock.json index.html vite.config.ts nginx.conf src/main.tsx; do test -f "$probe/export/$path"; done
fi
printf 'Context exclusions verified: %s\n' "$component"
