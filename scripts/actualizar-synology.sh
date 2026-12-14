#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    echo "Uso: $0 NOMBRE_DEL_PROYECTO RUTA_ABSOLUTA_AL_ARCHIVO_ENV" >&2
    exit 2
fi
project=$1
env_file=$2
case "$project" in
    ''|[!a-z0-9]*|*[!a-z0-9_-]*) echo "Indica el nombre del proyecto en Container Manager." >&2; exit 2 ;;
esac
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
rollback_file="$lock/rollback.yml"
trap 'rm -f "$rollback_file"; rmdir "$lock"' EXIT
trap 'exit 1' HUP INT TERM

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "Hay cambios locales en archivos versionados. Revísalos antes de actualizar." >&2
    exit 1
fi

export GIT_TERMINAL_PROMPT=0
git pull --ff-only
revision=$(git rev-parse HEAD)
marker="$git_dir/synology-deployed-$project"
failed="$git_dir/synology-failed-$project"
if [ -f "$failed" ] && [ "$(cat "$failed")" = "$revision" ] && [ ! "$env_file" -nt "$failed" ]; then
    echo "La revisión $revision ya falló. Revisa los registros antes de volver a intentarla." >&2
    exit 1
fi
if [ -f "$marker" ] && [ "$(cat "$marker")" = "$revision" ] && [ ! "$env_file" -nt "$marker" ]; then
    echo "SuperRadar ya está en la revisión $revision."
    exit 0
fi

compose() {
    docker compose --env-file "$env_file" -p "$project" -f docker-compose.yml "$@"
}

wait_for_health() {
    for attempt in 1 2 3 4 5 6 7 8 9 10 11 12; do
        container=$("$@" ps -q superradar) || return 1
        if [ -n "$container" ] && docker exec "$container" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/healthz', timeout=3).close()" >/dev/null 2>&1; then
            return 0
        fi
        [ "$attempt" -eq 12 ] || sleep 5
    done
    return 1
}

compose config -q
running=$(compose ps -q superradar)
rollback_image="superradar:rollback-$project"
if [ -n "$running" ]; then
    previous=$(docker inspect -f '{{.Image}}' "$running")
    docker tag "$previous" "$rollback_image"
fi

compose build superradar
if compose up -d --no-build superradar && wait_for_health compose; then
    printf '%s\n' "$revision" > "$marker"
    rm -f "$failed"
    echo "SuperRadar actualizado a $revision."
    exit 0
fi

printf '%s\n' "$revision" > "$failed" || echo "No se pudo guardar el marcador de revisión fallida." >&2
echo "La revisión $revision no arrancó o no superó el control de salud. Revisa los registros." >&2
if [ -n "$running" ]; then
    printf 'services:\n  superradar:\n    image: %s\n' "$rollback_image" > "$rollback_file"
    if compose -f "$rollback_file" up -d --no-build --pull never --force-recreate superradar &&
        wait_for_health compose -f "$rollback_file"; then
        echo "Se ha restaurado la imagen anterior con el mismo volumen de datos." >&2
    else
        echo "No se pudo verificar el arranque de la imagen anterior ($rollback_image)." >&2
    fi
fi
exit 1
