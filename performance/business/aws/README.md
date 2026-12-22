# 서울 리전의 일회성 부하 테스트 환경

도구와 로컬 저장소는 [준비 절차](../README.md#실행-전-확인)에 맞춘다. 저장소 루트에서 `P="$PWD/performance/business"`를 설정한다. 앱 서버와 부하 발생기를 분리해 SSH 연결이 끊겨도 부하가 유지되도록 한다. 두 EC2가 같은 가용 영역에 있어 브라우저 측정값에 사무실에서 AWS로 접속할 때의 인터넷 지연은 포함되지 않는다.

최초 시험은 기본 [버전 목록](../environment/versions)을 사용한다. **12월 21일 결과를 재현하려면 스택을 만들기 전에 [교차 검증 절차](#12월-21일-교차-검증)부터 확인한다.** 두 시험은 종료 예약과 비교 대상이 다르다.

## 생성

1. 개발 환경과 겹치지 않는 별도 스택을 만든다. [stack.json](stack.json)에 서울 리전의 Ubuntu 24.04 amd64 이미지 ID, 일회용 키 페어 이름, 운영자 공인 IPv4 주소 한 개(`/32`), `erp250-lab-`으로 시작하는 새 DB 식별자, 무작위 40자리 16진수 암호를 전달한다. 암호는 권한 600인 임시 파라미터 파일로 전달한다.
2. CloudFormation 출력에서 AppPrivate, ClientPrivate와 DB 주소를 확인한다. App의 18443 포트는 Client 보안 그룹에만, 비공개 DB의 5432 포트는 두 EC2에만 허용한다. 개발 서버 인증서·시크릿·데이터를 복사하지 않는다.
3. 로컬에서 `stage.sh`로 만든 디렉터리에 들어가 `python3 "$P/environment/sandbox.py"`를 실행한다. 그 아래 비공개 디렉터리에서 DB 암호를 `pw`로 저장하고 `python3 "$P/aws/prepare.py" "$AppPrivate" "$DB"`를 실행한다. 테스트 전용 인증서와 키는 `cert/server.pem`, `cert/key.pem`으로 만들고 인증서의 SAN에는 AppPrivate IP를 넣는다. 생성 파일은 커밋하지 않는다.

## 실행

각 호스트의 작업 위치는 `/home/ubuntu`다. 두 호스트에서 초기 패키지 설치 완료 표시인 `/tmp/ok`를 확인한다. 각 호스트에서는 **아래 파일을 하위 폴더 없이 작업 디렉터리에 둔다.** [prepare.py](prepare.py)가 Client의 Python·JS 파일에 테스트 서버 주소를 반영하므로 그 복사본을 사용한다.

| 대상 | 저장소에서 가져올 파일 |
| --- | --- |
| Client 준비·실행 | [requirements.txt](../requirements.txt), [client.sh](hosts/client.sh), [remote-run.sh](hosts/remote-run.sh), [db-profile.sql](../metrics/db-profile.sql) |
| App 실행 | [app.sh](hosts/app.sh), [nginx.conf](../environment/nginx.conf), [metrics.sh](../metrics/metrics.sh) |
| 첫 화면·DB 지연 조사 | [probes](probes/)의 [사전 조회](probes/preflight_items.py), [대기 표본 수집](probes/wait_probe.py), [시작 시각 분석](probes/analyze_start.py), [DB 시계 측정](probes/clock_probe.sql) |

- **Client** — ubuntu 계정으로 `bash client.sh`를 실행한다. 생성한 Python·JS 파일과 `.pgpass`(권한 600), `init.sql`, 테스트 직원용 `password`, 인증서의 공개 부분을 전송한다. 새 DB인지 확인한 뒤 `PGSSLMODE=require psql -h "$DB" -U postgres -v ON_ERROR_STOP=1 -f init.sql`로 한 번만 초기화한다.
- **App** — JAR 7개, `web`, `outbox`, 변환한 `compose.json`, `cert`를 보낸다. 전용 RDS를 쓰므로 App에 복사한 `metrics.sh`에서만 로컬 PostgreSQL 컨테이너 확인 줄을 제외한다. `sudo docker build -t erp250-relay outbox` 후 `sudo systemd-run --unit=erpstack bash /home/ubuntu/app.sh`를 실행한다. 기동 로그와 디스크 잔량을 확인한다.
- **사전 검증** — Client에서 `venv/bin/python races.py`를 실행하고 Chrome 실행 경로를 remote-run.sh와 같이 설정해 `venv/bin/python run.py --smoke`로 주문번호와 화면을 대조한다. 재고 불일치나 외부 수신자가 있으면 중단한다.
- **본 실행** — Client에서 `sudo systemd-run --unit=erp250 --uid=ubuntu -p LimitNOFILE=8192 bash /home/ubuntu/remote-run.sh`를 실행한다. `journalctl -u erp250`과 complete 파일에서 종료 코드를 확인한다. 99는 업무 오류가 기준을 넘은 경우다. 종료 후 20초 시점의 DB와 시작 기록을 비교한다.

## 정리

App의 Grafana는 로컬 18301 포트로만 제공한다. SSH 터널을 통해 그래프를 저장하고, App의 app-stats.log와 Client의 결과 파일을 회수한다. **EC2가 예약대로 종료돼도 RDS는 남는다.** 일회성 스택을 삭제하고 DELETE_COMPLETE와 DB 삭제를 확인한 뒤 임시 키 페어도 삭제한다. 이 스택의 DB는 삭제 시 스냅샷을 남기지 않는다.

## 알림과 DB 지표를 포함하는 회차

App용 `compose.json`을 만든 디렉터리에서 `python3 "$P/metrics/enable-metrics.py"`를 실행한다. 새 스택마다 키를 생성하고 `metrics-token`은 App에만 권한 600으로 복사한다. App에서 [app.sh](hosts/app.sh)를 root로 실행하면 [metrics.sh](../metrics/metrics.sh)도 함께 실행된다.

### 버전별 수집 기준

12월 21일 교차 검증에서는 두 버전에 [같은 설정](../metrics/enable-metrics.py)을 적용했다. **부품·알림 지표는 최종 버전(B)에서만 수집할 수 있다.**

| 확인 항목 | 최초 A (1·4·5회차) | 최종 B (2·3·6회차) |
|---|---|---|
| 실시간 알림(SSE) 연결 상한 | 25초 고정 | `NOTIFICATION_STREAM_SECONDS=120` 적용 시 120초 |
| Gateway 수집 상태 `up{job="gateway"}` | 1 | 1 |
| 부품·알림 수집 상태 `up{job="workload"}` | 두 서비스 모두 지표 미지원 | `item`과 `notification`이 각각 1 |

두 버전 모두 액세스 토큰이 먼저 만료되면 그때 연결을 닫는다. B도 설정을 생략하면 상한은 25초다. 120초 시험에는 연결 중 계정 정지 여부를 다시 확인하는 B의 Gateway를 함께 사용한다.

Grafana에서 250명 유지 구간이 끝나는 시각을 기준으로 아래 쿼리를 실행한다. 각 대상의 10분간 수집 상태 최솟값을 확인할 수 있다.

```promql
min by (job, service) (min_over_time(up[10m]))
```

A의 부품·알림에는 Prometheus 지표를 내보내는 모듈이 없어 두 대상의 `up`이 0으로 기록됐다. 이 값만으로 서비스 장애를 판단하거나 누락된 응답 시간을 0ms로 계산하지 않는다.

두 버전의 응답 시간은 `events.jsonl`에서 비교한다. 업무 API는 `api`, 알림 목록 조회는 [측정 스크립트](../run.py)의 `ready`와 `changed` 이벤트를 사용한다.

`monitoring/dashboards/delivery.json`을 가져올 때 데이터 소스 UID는 `erp-prometheus`로 지정한다. 이벤트 지연은 업무 이벤트가 발생해 수신자별 알림함에 처음 저장될 때까지의 시간이다. 사용자가 화면을 본 시간은 포함하지 않는다.

Gateway·알림·부품만 교체한 실험은 [알림 개선 후 재검증](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/business-load-test-results#알림-개선-후-aws-250명-재검증)이다. 12월 21일 비교에서는 판매·구매·재고도 교체했다.

SSH 터널을 연결하고 테스트용 Grafana 암호를 실행 디렉터리의 `metrics/grafana.key`에 권한 600으로 저장한다. 다음 두 명령에서 시작·종료 시각은 250명 유지 구간의 Unix 밀리초다.

```bash
python3 "$P/metrics/grafana.py" "$START_MS" "$END_MS" api.png
python3 "$P/metrics/grafana.py" "$START_MS" "$END_MS" delivery.png delivery
```

## 지연 원인 확인

- 혼합 시험 전에 테스트 RDS가 `pg_stat_statements`를 로드하는지 확인한다. 전용 DB에서만 확장을 설치한다. Client의 `queries-before.psv`와 `queries-after.psv`에서 DB와 쿼리 ID가 같은 행을 찾는다. 누적 실행 시간의 증가량을 호출 수 증가량으로 나누면 이번 실행의 평균이다. SQL 원문은 저장하지 않는다. `resources.log`의 잠금 대기는 2초 표본이므로 짧은 대기는 빠질 수 있다.
- App의 `cpu.log`는 cgroup v2의 컨테이너별 누적 CPU 사용 시간과 제한 횟수를 담는다. 같은 컨테이너 ID에서만 차이를 구한다. JVM은 Prometheus의 `increase(jvm_gc_pause_seconds_sum[10m])`으로 GC 중단 시간을 확인한다.
- Gateway의 `erp_gateway_stage_seconds`는 인증에 성공한 요청의 JWT·Redis 검사, 전달 전 라우팅, 전달 직전부터 응답 커밋까지 걸린 시간을 구분한다. 마지막 구간은 네트워크도 포함한다. 단계별 p95를 더해 전체 p95로 해석할 수 없다.
- 본 실행 기록을 저장한 뒤 Client에서 `SSL_CERT_FILE=$PWD/cert/server.pem ./k6-*/k6 run --summary-export=search.json search.js`와 `venv/bin/python number_race.py`를 실행한다. 동시 등록은 두 요청의 실행 시간이 겹치고, 둘 다 201을 반환하며 발급 번호가 모두 달라야 통과한다.

## 첫 화면과 매분 첫 1초 비교

전용 Client에서만 실행한다. 각 회차 전에 같은 DB 초기 상태를 복원하고 앱을 재시작한다. 준비가 끝나면 Client의 실행 디렉터리에서 아래 세 조건 중 하나만 실행하고 기존 250명 시나리오를 시작한다. 세 조건 모두 테스트 직원으로 로그인한다.

| 명령 | 로그인 후 부품 조회 |
|---|---|
| `venv/bin/python preflight_items.py cold` | 없음 |
| `venv/bin/python preflight_items.py one` | 1건 |
| `venv/bin/python preflight_items.py page` | 1건, 이어서 20건 |

`preflight_items.py`는 주소가 변환된 `races.py`와 같은 곳에 둔다. 시험에서는 Gateway를 경유한다. 개발 배포에서는 라우터에서 전환 전 후보 슬롯으로 직접 요청한다.

- 매 회차 시작 직전 전용 Client에서 `PGHOST`를 테스트 RDS 주소로 지정하고 `venv/bin/python wait_probe.py > waits.jsonl`을 별도 프로세스로 실행한다. psycopg 3과 권한 600의 .pgpass가 필요하다. 시험 종료 시 프로세스를 정리한다. 매분 59초부터 다음 분 3초 전까지 0.1초, 나머지는 1초 간격이므로 표본 수를 그대로 비교하지 않는다.
- 각 회차에 `result.json`, `run-*/events.jsonl`, `waits.jsonl`, 기동 후 수집한 요청 로그(`gateway.gz`, `erp-item.gz`)를 모은다. `python3 analyze_start.py 회차디렉터리`로 첫 부품 화면과 서버 시간을 요청 ID로 연결한다. 브라우저의 requestOffsetMs는 문서 탐색 시작부터 API 요청까지, responseEndMs는 해당 요청 시작부터 응답 수신 완료까지다. 화면에는 표가 표시되는 시간도 포함된다.
- 별도 비교에서는 업무 앱을 모두 멈추고 격리된 PostgreSQL과 RDS에 동시에 `psql -XAt -v ON_ERROR_STOP=1 -f clock_probe.sql`을 실행한다. 각각 인접한 DB 시각의 차이를 구하고 뒤 시각의 초 단위로 구분한다. 20ms 대기의 실제 간격을 재며 네트워크 왕복 시간은 포함하지 않는다.

## 12월 21일 교차 검증

[최초·최종 비교 결과](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/business-load-test-results#최종-비교의-실행-기록)는 같은 전용 서버에서 **A → B → B → A → A → B** 순으로 측정했다. 두 회차씩 한 쌍이다. 12월 18일의 측정값을 A로 쓰면 DB 위치까지 달라진다.

### 1. 두 버전 빌드

| 구분 | 버전 파일 | 교체 대상 |
|---|---|---|
| A · 최초 | [versions](../environment/versions) | 12월 18일에 보관한 빌드 |
| B · 최종 | [versions-2026-12-21](../environment/versions-2026-12-21) | Gateway, 부품, 알림, 판매, 구매, 재고 |

각 파일에는 인증과 프론트엔드를 포함한 8개 커밋이 있다. [준비 조건](../README.md#실행-전-확인)에 따라 `ERP_ROOT`를 지정하고 각 저장소에서 두 파일의 커밋을 읽을 수 있는지 확인한다. 아래 명령은 infra 루트에서 실행한다. 기존 빌드가 없으면 A도 소스에서 다시 빌드한다.

```bash
P="$PWD/performance/business"
WORK="$(mktemp -d)"
ERP_VERSIONS_FILE="$P/environment/versions" bash "$P/stage.sh" "$WORK/A"
ERP_VERSIONS_FILE="$P/environment/versions-2026-12-21" bash "$P/stage.sh" "$WORK/B"
cmp "$P/environment/versions" "$WORK/A/versions"
cmp "$P/environment/versions-2026-12-21" "$WORK/B/versions"
```

인증 JAR과 프론트 빌드는 한 벌만 사용한다. A와 B의 `outbox/`를 각각 빌드해 전송기 이미지 두 개를 준비한다. 버전별로 JAR 6개와 전송기 이미지를 한 세트로 관리한다.

### 2. 공통 환경과 측정 도구

- [생성 절차](#생성)를 따르되 전용 스택 복사본에서 **두 EC2의 종료 예약**을 확인한다. 기본 100분은 본 시험만 126분인 여섯 회차를 마치기에 짧다. 당시에는 두 호스트 모두 260분, 루트 디스크는 암호화된 gp3 20GiB(종료 시 삭제)로 설정했다. 완료 후에는 예약을 기다리지 않고 [정리](#정리)한다.
- 서울 리전에서 App과 Client는 각각 `m7i-flex.large`(2a), PostgreSQL 17.12는 `db.t4g.micro`(2c)였다. 서브넷 그룹만으로 DB 위치가 정해지지 않으므로 생성 후 실제 가용 영역을 기록한다. RDS Enhanced Monitoring 수집 간격은 1초였다.
- `$WORK/B`에서 `python3 "$P/environment/sandbox.py"`를 한 번 실행하고 [생성 절차](#생성)의 `aws/prepare.py`로 공통 설정을 만든다. [지표 설정](#알림과-db-지표를-포함하는-회차)은 한 번만 적용하고, 회차마다 [버전별 수집 기준](#버전별-수집-기준)에 따라 확인한다.
- `nginx.conf`는 `$P/environment`에서, `preflight_items.py`는 `$P/aws/probes`에서 복사한다. `$WORK/B/password`는 Client 실행 디렉터리로 복사한다. Gateway·부품·판매·재고는 두 버전 모두 JVM GC와 safepoint 로그를 남겼다.
- 공통 실행기는 [infra 726645a](https://github.com/Hyundai-Autoever-4th-ERP/infra/tree/726645aefcd966ba7787a26eeeb029b49acdf8dd/performance/business)의 `run.py`, `business.js`, `report.py`를 사용했다. k6는 1.4.2였다. `prepare.py`가 생성한 **Client용 복사본**에서만 아래처럼 `ms` 뒤에 대기 시간, 기록 시각, 수신 시간을 추가했다. 두 버전 모두 API p95 계산에는 `ms`를 쓴다.

```js
ms: r.timings.duration, waitMs: r.timings.waiting, endMs: Date.now(), recvMs: r.timings.receiving,
```

위 한 줄은 `send("/event", …)` 안의 기존 `ms: r.timings.duration,` 한 줄을 대체한다.

### 3. 회차마다 같은 상태로 시작

[실행 절차](#실행)의 사전 검증을 한 번 수행한다. 동시 요청 27건의 기록과 예비 시험 결과를 확인하고 알림 전송이 끝나면 앱을 멈춘다. 이때의 전용 DB 6개를 원본으로 보관한다. **공유 개발 DB와 Redis는 사용하지 않는다.**

1. 앱을 멈춘 상태에서 해당 버전의 JAR 6개와 전송기 이미지로 교체한다. 기존 전송기 컨테이너 3개를 제거한다.
2. 전용 DB 6개를 같은 원본에서 복원하고 테스트 Redis를 비운다. 앱과 전송기 3개를 시작한 뒤 컨테이너 안의 JAR 해시와 전송기 이미지 ID가 준비한 버전과 일치하는지 확인한다.
3. Client에서 `venv/bin/python preflight_items.py page`로 부품 첫 페이지를 1건, 20건 순서로 조회한다. 회차마다 `erp250-1`, `erp250-2`처럼 systemd 유닛 이름을 바꿔 [본 실행](#실행)을 시작한다. 별도 DB 연결에서는 `SELECT 1` 응답 후 90ms씩 기다리며 왕복 시간을 기록했다.
4. 각 회차의 종료 코드와 `result.json`, `run-*/events.jsonl`, 전후 DB 집계, 요청 로그를 회차별로 보관한다. 다음 실행 전에 `.business-run-started`, `complete`, 이전 `run-*`도 함께 옮긴다. 예비 시험 기록을 본 시험에 합산하지 않는다.

### 4. 결과 집계

- `result.json`의 `start`를 기준으로 이벤트 시각 `at`이 **540초 이상 1,140초 미만**인 10분을 집계한다. `kind=api`이면서 `status`가 있는 요청의 `ms`를 정렬하고 `ceil(건수 × 0.95)`번째 값을 구한다. A는 1·4·5회, B는 2·3·6회 p95의 중앙값을 비교한다. 변화율은 반올림 전에 계산한다.
- 화면별 p95·최댓값·기준 초과 횟수는 `screen`에서 구한다. 부품 2초 이상, 판매 5초 이상을 센다. `screen_fail`은 별도로 센다. [측정 코드](../run.py)는 매번 페이지를 새로 열고 표를 확인한 뒤 두 프레임을 기다린다. API 소요 시간과 화면 표시 시간은 별도 지표다.
- 주문번호 충돌, 재고 이동, 수신자별 알림은 준비·종료를 포함한 회차당 21분을 대조한다. 같은 조건으로 실행해도 사용자의 대기 시간과 처리 건수는 달라질 수 있다.
