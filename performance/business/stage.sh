#!/bin/bash
# Export pinned revisions without switching any teammate's working copy.
set -euo pipefail
dest=${1:?absolute path for a new staging directory outside the repository}
base=$(git rev-parse --show-toplevel)
case "$dest" in
    "$base"|"$base"/*) echo "Use a private directory outside infra" >&2; exit 2 ;;
    /*) ;;
    *) exit 2 ;;
esac
mkdir -m 700 "$dest"
: "${ERP_ROOT:?directory containing erp-auth, erp-frontend and the other service clones}"
if [[ -x /usr/libexec/java_home ]]; then
    export JAVA_HOME=$(/usr/libexec/java_home -v25)
fi
while read -r service ref; do
    repo=$ERP_ROOT/erp-$service
    if [[ $service == gateway ]]; then repo=$base; fi
    src=$dest/src/$service
    mkdir -p "$src" "$dest/db/$service"
    echo "$service $(git -C "$repo" rev-parse "$ref^{commit}")" | tee -a "$dest/versions"
    git -C "$repo" archive "$ref" | tar -xf - -C "$src"
    if [[ $service == frontend ]]; then
        (cd "$src"; npm ci --no-audit --no-fund; npx --no-install vite build; cp -R dist "$dest/web")
    else
        (cd "$src"; bash gradlew --max-workers=3 bootJar)
        jar=$(find "$src" -path '*/build/libs/*.jar' ! -name '*plain.jar')
        cp "$jar" "$dest/$service.jar"
        if [[ $service != gateway ]]; then cp "$src"/src/main/resources/*.sql "$dest/db/$service/"; fi
    fi
done < "${ERP_VERSIONS_FILE:-$base/performance/business/environment/versions}"
cp "$dest/src/gateway/compose.dev.yaml" "$dest/"
cp -R "$dest/src/gateway/outbox" "$dest/"
