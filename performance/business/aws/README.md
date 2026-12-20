# 서울 리전의 일회성 부하 테스트 환경

[로컬 준비 절차](../README.md)와 같은 버전을 사용한다. 앱 서버와 부하 발생기를 분리해 SSH 연결이 끊겨도 부하가 유지되도록 한다. 두 EC2가 같은 가용 영역에 있어 브라우저 측정값에 사무실에서 AWS로 접속할 때의 인터넷 지연은 포함되지 않는다.

## 생성

1. 개발 환경과 겹치지 않는 별도 스택을 만든다. `stack.json`에 서울 리전의 Ubuntu 24.04 amd64 이미지 ID, 일회용 키 페어 이름, 운영자 공인 IPv4 주소 한 개(`/32`), `erp250-lab-`으로 시작하는 새 DB 식별자, 무작위 40자리 16진수 암호를 전달한다. 암호는 권한 600인 임시 파라미터 파일로 전달한다.
2. CloudFormation 출력에서 AppPrivate, ClientPrivate와 DB 주소를 확인한다. App의 18443 포트는 Client 보안 그룹에만, 비공개 DB의 5432 포트는 두 EC2에만 허용한다. 개발 서버 인증서·시크릿·데이터를 복사하지 않는다.
3. 로컬에서 `stage.sh`로 만든 디렉터리에 들어가 `python3 "$P/sandbox.py"`를 실행한다. 그 아래 비공개 디렉터리에서 DB 암호를 `pw`로 저장하고 `python3 "$P/aws/prepare.py" "$AppPrivate" "$DB"`를 실행한다. 테스트 전용 인증서와 키는 `cert/server.pem`, `cert/key.pem`으로 만들고 인증서의 SAN에는 AppPrivate IP를 넣는다. 생성 파일은 커밋하지 않는다.

## 실행

각 호스트의 작업 위치는 `/home/ubuntu`다. 두 호스트에서 초기 패키지 설치 완료 표시인 `/tmp/ok`를 확인한다.

- **Client** — `requirements.txt`와 `client.sh`를 보내 ubuntu로 `bash client.sh`를 실행한다. 생성한 Python·JS 파일과 .pgpass(권한 600), init.sql, 테스트 직원용 password, 인증서 공개 부분, `remote-run.sh`와 `db-profile.sql`을 전송한다. 새 DB인지 확인한 뒤 `PGSSLMODE=require psql -h "$DB" -U postgres -v ON_ERROR_STOP=1 -f init.sql`로 한 번만 초기화한다.
- **App** — JAR 7개, web, outbox, nginx.conf, 변환한 compose.json, cert, app.sh를 보낸다. metrics.sh는 로컬 PostgreSQL 컨테이너 확인 줄만 제외한다. `sudo docker build -t erp250-relay outbox` 후 `sudo systemd-run --unit=erpstack bash /home/ubuntu/app.sh`를 실행한다. 기동 로그와 디스크 잔량을 확인한다.
- **사전 검증** — Client에서 `venv/bin/python races.py`를 실행하고 Chrome 실행 경로를 remote-run.sh와 같이 설정해 `venv/bin/python run.py --smoke`로 주문번호와 화면을 대조한다. 재고 불일치나 외부 수신자가 있으면 중단한다.
- **본 실행** — Client에서 `sudo systemd-run --unit=erp250 --uid=ubuntu -p LimitNOFILE=8192 bash /home/ubuntu/remote-run.sh`를 실행한다. `journalctl -u erp250`과 complete 파일에서 종료 코드를 확인한다. 99는 업무 오류가 기준을 넘은 경우다. 종료 후 20초 시점의 DB와 시작 기록을 비교한다.

## 정리

App의 Grafana는 로컬 18301 포트로만 제공한다. SSH 터널을 통해 그래프를 저장하고, App의 app-stats.log와 Client의 결과 파일을 회수한다. **EC2의 100분 후 종료 예약은 RDS를 정리하지 않는다.** 일회성 스택을 삭제하고 DELETE_COMPLETE와 DB 삭제를 확인한 뒤 임시 키 페어도 삭제한다. 이 스택의 DB는 삭제 시 스냅샷을 남기지 않는다.

## 알림과 DB 지표를 포함하는 회차

1. App용 compose.json을 만든 직후 같은 디렉터리에서 `python3 "$P/enable-metrics.py"`를 실행한다. 생성한 metrics-token은 App에만 600으로 복사한다. 키는 실행마다 새로 생성한다. App에서 metrics.sh는 root로 실행한다.
2. stream.seconds 설정을 지원하는 알림 이미지와 스트림의 정지 여부를 다시 검사하는 Gateway를 함께 사용한다. 이 실험에서만 연결 상한을 120초로 설정한다. 토큰 만료가 먼저 오면 그 시점에 종료한다.
3. Grafana의 Prometheus에서 `up{job="workload"}` 두 대상이 모두 1인지 확인한다. `monitoring/dashboards/delivery.json`을 가져올 때 데이터 소스 UID는 테스트 환경의 erp-prometheus로 지정한다. 이벤트 지연은 업무 이벤트 발생 시각부터 수신자별 최초 알림함 커밋까지다. 사용자가 화면을 본 시간은 포함하지 않는다.

기본 `versions`는 최초 측정용이다. 재측정할 때는 이 파일을 복사해 gateway, notification, item 세 줄의 SHA를 [비교 결과](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/business-load-test-results)에 기록한 커밋으로 바꾼다. 각 저장소에서 해당 커밋을 가져온 후 복사본의 절대 경로를 `ERP_VERSIONS_FILE`로 지정해 stage.sh를 실행한다.

SSH 터널을 연결하고 테스트용 Grafana 암호를 실행 디렉터리의 `metrics/grafana.key`에 권한 600으로 저장한다. 다음 두 명령에서 시작·종료 시각은 250명 유지 구간의 Unix 밀리초다.

```bash
python3 "$P/grafana.py" "$START_MS" "$END_MS" api.png
python3 "$P/grafana.py" "$START_MS" "$END_MS" delivery.png delivery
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
- 각 회차에 `result.json`, `run-*/events.jsonl`, `waits.jsonl`, 해당 기동 이후 요청 로그인 `gateway.gz`와 `erp-item.gz`를 모은다. `python3 analyze_start.py 회차디렉터리`로 첫 부품 화면과 서버 시간을 요청 ID로 연결한다. 브라우저의 requestOffsetMs는 문서 탐색 시작부터 API 요청까지, responseEndMs는 해당 요청 시작부터 응답 수신 완료까지다. 화면에는 표가 표시되는 시간도 포함된다.
- 별도 비교에서는 업무 앱을 모두 멈추고 격리된 PostgreSQL과 RDS에 동시에 `psql -XAt -v ON_ERROR_STOP=1 -f clock_probe.sql`을 실행한다. 각각 인접한 DB 시각의 차이를 구하고 뒤 시각의 초 단위로 구분한다. 20ms 대기의 실제 간격을 재며 네트워크 왕복 시간은 포함하지 않는다.
