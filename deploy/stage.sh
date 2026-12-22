#!/bin/sh
# SSM과 배포 스크립트가 /opt/erp에서 함께 찾는 파일만 모은다.
set -eu
[ "$#" -eq 1 ] && [ -n "$1" ] || { echo "Usage: $0 NEW_DIRECTORY" >&2; exit 2; }
case "$1" in
    /*) dest=$1 ;;
    *) dest=$PWD/$1 ;;
esac
cd "$(dirname "$0")"
mkdir "$dest"
cp deploy-service.sh blue-green.py check-dev-api.sh slot_check.py \
    diagnostics/observe-dev.sh images/list-old-images.py "$dest/"
chmod 755 "$dest"/*.sh "$dest/list-old-images.py"
chmod 644 "$dest/blue-green.py" "$dest/slot_check.py"
