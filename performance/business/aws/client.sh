set -e
cd /home/ubuntu
while ! test -e /tmp/ok; do sleep 3; done
python3 -m venv venv
venv/bin/pip install -q -r requirements.txt
sudo venv/bin/playwright install-deps chromium
venv/bin/playwright install chromium
curl -fLsS https://github.com/grafana/k6/releases/download/v1.4.2/k6-v1.4.2-linux-amd64.tar.gz -o k6.tar.gz
tar -xzf k6.tar.gz
touch client.ok
