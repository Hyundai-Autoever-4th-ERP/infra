#!/bin/sh
# Compose bind mounts, systemd and the RDS restore check use the installed paths.
set -eu
[ "$#" -eq 1 ] && [ -n "$1" ] || { echo "Usage: $0 NEW_DIRECTORY" >&2; exit 2; }
case "$1" in
    /*) dest=$1 ;;
    *) dest=$PWD/$1 ;;
esac
cd "$(dirname "$0")"
umask 022
mkdir "$dest"
mkdir "$dest/dashboards" "$dest/provisioning" "$dest/provisioning/dashboards" "$dest/provisioning/datasources"

for file in stack/*.sh stack/*.yaml aws/*.py collectors/*.py collectors/*.sh collectors/*.sql \
    systemd/*.service systemd/*.timer nginx/*.conf nginx/*.sh prometheus/*.yml prometheus/*.sh \
    logs/*.config logs/*.yaml logs/*.py logs/*.sh logs/*.service logs/*.timer \
    dashboards/*.json provisioning/dashboards/*.yaml provisioning/datasources/*.yaml; do
    case "$file" in
        dashboards/*|provisioning/*) target=$dest/$file ;;
        *) target=$dest/${file##*/} ;;
    esac
    [ ! -e "$target" ] || { echo "Duplicate deployment path: $target" >&2; exit 1; }
    [ -f "$file" ] && [ ! -L "$file" ] || { echo "Invalid source: $file" >&2; exit 1; }
    cp "$file" "$target"
    if [ -x "$file" ]; then chmod 755 "$target"; else chmod 644 "$target"; fi
done
