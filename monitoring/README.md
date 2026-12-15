# 개발 서버 모니터링

[Grafana 로그인](https://cog-monitor.duckdns.org/login) · [현대파츠 ERP · 개발 서버](https://cog-monitor.duckdns.org/d/erp-dev) · [대시보드 설정](dashboards/overview.json)

## 팀원 접속 방법

1. 브라우저에서 대시보드를 연다. 포트 포워딩이나 AWS 콘솔 접속은 필요 없다.
2. 개인 Grafana 계정으로 로그인한다. 기존 팀원 네 명의 아이디는 Jenkins와 같고 비밀번호는 별도다. 처음 로그인하면 프로필에서 초기 비밀번호를 변경한다.
3. **Gateway 지표 수집**이 정상인지 확인한 뒤 **Redis 차단 키 조회**와 **공개 도메인 · 서비스 상태**를 본다. Gateway 지표가 끊기면 Redis 상태도 판단할 수 없다.

대시보드에는 9개 패널이 있고 기본 새로고침 간격은 15초다. 요청량과 HTTP 오류, 응답 시작까지 걸린 시간, Gateway의 CPU와 JVM 메모리도 확인할 수 있다.

| 권한 | 사용 범위 |
| --- | --- |
| 조직 관리자(`Admin`) | 팀원별 계정으로 조직의 대시보드, 데이터 소스, 멤버를 관리한다. |
| 서버 관리자 | 인프라 담당자가 서버 전체 설정과 계정을 관리한다. 공용 로그인에 사용하지 않는다. |

익명 열람과 자체 회원 가입은 꺼져 있다. 계정이 없거나 비밀번호를 분실하면 인프라 담당자에게 요청한다. 비밀번호와 토큰은 문서, 로그, 단체 채팅에 남기지 않는다.

## 경보가 발생했을 때

| 증상 | 확인할 곳 |
| --- | --- |
| Gateway 지표가 1분 이상 끊김 | 활성 슬롯과 `127.0.0.1:19091/actuator/prometheus` 응답을 확인한다. 내부 Nginx가 외부 요청과 같은 슬롯 설정을 읽는다. |
| Redis 조회가 실패하거나 Gateway 수집은 정상인데 Redis 지표만 누락된 상태가 45초 이상 지속 | Gateway 전용 계정의 연결과 차단 키 조회 권한을 확인한다. 15초마다 `EXISTS blocked:infra-check`를 실행하며 키가 없어도 명령이 성공하면 정상이다. |
| 특정 서비스만 1분 이상 실패 | 공개 도메인의 해당 `/health/서비스명`과 서비스 로그를 확인한다. 6개가 함께 실패하면 DNS, TLS와 Nginx도 확인한다. |
| 같은 Gateway 라우트에 속한 URL의 최근 5분간 5xx 합계가 3건 이상인 상태가 30초간 지속 | 사용자에게 응답 헤더의 `X-Request-Id`만 받아 Gateway 로그의 `requestId`로 찾는다. 연동한 서비스에서는 같은 값으로 요청을 따라갈 수 있다. |

[경보 규칙](alerts.yml)의 현재 상태는 Prometheus의 `/alerts`에서 확인한다. 외부 메시지는 발송하지 않는다. 응답 시간 패널은 Gateway가 응답을 시작할 때까지 걸린 시간을 보여 준다. 스트림을 열어 둔 시간은 제외한다.

## 운영자용 내부 접속

개발 EC2의 [Nginx](nginx-grafana.conf)는 모니터링 도메인의 HTTPS 요청을 Grafana(`127.0.0.1:13000`)로 전달한다. Grafana는 [서버 내부 데이터 소스](provisioning/datasources/prometheus.yaml)를 통해 Prometheus를 조회한다.

Prometheus(`19090`), Gateway 지표(`19091`), 상태 점검 도구(`19115`)는 EC2 내부에서만 접근한다. Prometheus의 경보를 직접 확인할 때만 AWS 세션 권한으로 아래 명령을 실행하고 [로컬 경보 화면](http://127.0.0.1:19090/alerts)을 연다.

```sh
aws ssm start-session --target "$ERP_DEV_INSTANCE_ID" \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["19090"],"localPortNumber":["19090"]}'
```

서버 관리자의 초기 암호 파일은 최초 설치 시 `/opt/erp/.monitoring/grafana-password`에 생성된다. [검증 스크립트](verify.sh)도 이 파일로 인증하므로 서버 관리자 암호를 변경할 때는 파일도 함께 갱신한다. 팀원의 개인 비밀번호 변경은 검증에 영향을 주지 않는다.

## 최초 설치와 검증

1. 해당 버전의 `compose.dev.yaml`과 `monitoring/`을 개발 EC2의 `/opt/erp`에 반영한다. Jenkins에서 같은 커밋의 Gateway를 배포한다.
2. 슬롯 전환이 끝난 뒤 서버에서 관리자 권한으로 아래 명령을 실행한다. 모니터링 컨테이너만 재생성하고 기존 데이터 볼륨을 유지한다.
3. 마지막 줄에서 패널 9개, 데이터 소스, Redis 조회와 6개 서비스가 모두 통과했는지 확인한다. 새 서버라면 다음 절의 HTTPS 설정도 진행한다.

```sh
cd /opt/erp/monitoring
./activate.sh
./verify.sh
```

설치 전에는 저장소 루트에서 `sh ci/check-monitoring.sh`로 수집 설정과 경보 규칙을 검사할 수 있다. 모니터링만 중지할 때는 같은 서버 디렉터리에서 `GRAFANA_PASSWORD_FILE=/opt/erp/.monitoring/grafana-password docker compose stop`을 실행한다.

## Grafana HTTPS 설정과 갱신

1. DuckDNS에서 `cog-monitor.duckdns.org`가 `cog-erp.duckdns.org`와 같은 개발 EC2를 가리키는지 확인한다. 보안 그룹에는 HTTP와 HTTPS만 허용한다.
2. Grafana 버전을 바꿀 때는 기존 Compose 파일과 Grafana 데이터 볼륨을 백업한다. 배포할 커밋의 `monitoring/`을 반영하고 아래 명령을 실행한다. Grafana만 갱신하므로 전체 설치 스크립트를 다시 실행할 필요가 없다.
3. HTTPS 로그인과 패널 조회를 확인한다. 인증서는 기존 `erp-cert-renew.timer`가 갱신한다. 장애 시 스크립트가 복원하는 범위는 모니터링용 Nginx 설정이다. 버전까지 되돌릴 때는 Grafana만 멈추고 백업한 파일과 볼륨을 함께 복구한다.

```sh
cd /opt/erp/monitoring
./setup-https.sh
./verify.sh
```

## 용량과 한계

세 컨테이너의 메모리 제한 합계는 640 MiB, CPU 제한 합계는 0.7코어다. Prometheus 보존 기간은 최대 48시간이며 블록 용량은 180 MB를 목표로 한다. 쓰기 로그(WAL), 현재 수집 중인 데이터, 이미지와 Grafana 저장 공간도 고려한다. `df -h /`와 `docker stats --no-stream`으로 실제 여유를 확인한다.

서비스와 같은 개발 EC2에 있으므로 인스턴스가 멈추면 이 대시보드도 함께 멈춘다. 인스턴스 중단 감지는 외부 상태 점검이 필요하다.

## 개발 서버 검증 기록

2026년 12월 15일에 [HTTPS 설정 변경](https://github.com/Hyundai-Autoever-4th-ERP/infra/pull/61)을 배포하고 다음 항목을 확인했다.

| 항목 | 확인 결과 |
| --- | --- |
| 외부 접속 | 포트 포워딩을 종료한 뒤 Chrome에서 로그인 화면이 열렸다. HTTP 요청은 HTTPS로 전환됐다(`308`). |
| 권한과 세션 | 팀원 4명과 서버 관리자 1명 모두 로그인 후 패널 9개를 조회했다. 로그아웃한 세션의 사용자 조회는 `401`을 반환했다. |
| 지표와 접근 제한 | Grafana에서 6개 서비스의 정상 상태를 확인했다. 외부에서 모니터링 도메인의 `/metrics`와 `/api/v1/query`로 요청하면 `404`를 반환했다. |
| 인증서 | `erp-cert-renew.timer`가 활성화돼 있고 Grafana 인증서 갱신 모의 실행이 통과했다. |
