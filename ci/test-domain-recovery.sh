#!/bin/sh
set -eu
script=$(pwd)/resources/erp/deploy-dev.sh
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
mkdir "$root/source"
cd "$root/source"
git init -q
git -c user.name=test -c user.email=test@example.com commit --allow-empty -qm test
printf 'gateway receipt\n' > ../.gateway-receipt
cat > "$root/aws" <<'MOCK'
#!/bin/sh
case "$*" in
    *send-command*)
        printf '%s\n' "$*" > ../sent
        echo command-id ;;
    *--details*) echo 'No pending release' ;;
    *list-command-invocations*) echo Success ;;
    *) exit 2 ;;
esac
MOCK
chmod +x "$root/aws"
export PATH="$root:$PATH" ERP_SERVICE=erp-item AWS_REGION=test DEV_ECR_REGISTRY=test DEV_INSTANCE_ID=test
sh "$script" pending
grep -Eq 'service=erp-item,digest=sha256:0{64},operation=pending,release=none' ../sent
grep -Fxq 'gateway receipt' ../.gateway-receipt
