#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    echo "Uso: $0 NOMBRE_DEL_PROYECTO RUTA_ABSOLUTA_AL_ARCHIVO_ENV" >&2
    exit 2
fi
project=$1
env_file=$2
case "$env_file" in
    /*) ;;
    *) echo "Usa la ruta absoluta al archivo .env." >&2; exit 2 ;;
esac
test -f "$env_file" || { echo "No existe $env_file." >&2; exit 2; }

cd "$(dirname "$0")/.."
docker volume inspect "${project}_radar-data" >/dev/null ||
    { echo "Comprueba el nombre del proyecto actual: no se encontró su volumen radar-data." >&2; exit 1; }

git_dir=$(git rev-parse --absolute-git-dir)
lock="$git_dir/synology-update.lock"
mkdir "$lock" || { echo "Ya hay una actualización en curso." >&2; exit 1; }
trap 'rmdir "$lock"' EXIT
trap 'exit 1' HUP INT TERM

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "Hay cambios locales en archivos versionados. Revísalos antes de actualizar." >&2
    exit 1
fi

export GIT_TERMINAL_PROMPT=0
git pull --ff-only
revision=$(git rev-parse HEAD)
marker="$git_dir/synology-deployed-$project"
if [ -f "$marker" ] && [ "$(cat "$marker")" = "$revision" ] && [ ! "$env_file" -nt "$marker" ]; then
    echo "SuperRadar ya está en la revisión $revision."
    exit 0
fi

docker compose --env-file "$env_file" -p "$project" config -q
docker compose --env-file "$env_file" -p "$project" build superradar
docker compose --env-file "$env_file" -p "$project" up -d --no-build superradar
container=$(docker compose --env-file "$env_file" -p "$project" ps -q superradar)
test -n "$container"
for attempt in 1 2 3 4 5 6 7 8 9 10 11 12; do
    if docker exec "$container" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/healthz', timeout=3).close()" >/dev/null 2>&1; then
        printf '%s\n' "$revision" > "$marker"
        echo "SuperRadar actualizado a $revision."
        exit 0
    fi
    sleep 5
done
echo "SuperRadar no respondió al control de salud. Revisa los registros del contenedor." >&2
exit 1
