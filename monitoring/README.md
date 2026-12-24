# 개발 서버 모니터링

[Grafana 로그인](https://cog-monitor.duckdns.org/login) · [현대파츠 ERP · 개발 서버](https://cog-monitor.duckdns.org/d/erp-dev) · [대시보드 설정](dashboards/overview.json)

## 작업별 파일 위치

| 하려는 일 | 파일 위치 |
| --- | --- |
| 지표와 경보 기준 변경 | [Prometheus와 Alertmanager](prometheus/) |
| 대시보드와 데이터 소스 변경 | [화면별 JSON](dashboards/) · [Grafana 설정](provisioning/) |
| 서버·DB·업무 지표 수집 | [수집기](collectors/) · [실행 주기와 서비스](systemd/) |
| 요청 ID로 로그 조회 | [Alloy와 Loki](logs/) |
| 외부 감시·비용·DB 복원 관리 | [AWS 관리 스크립트](aws/) |
| Grafana HTTPS와 내부 지표 경로 변경 | [Nginx 설정](nginx/) |
| 개발 서버 설치 및 검증 | [배포 파일 준비](#배포-파일-준비) · [Compose와 실행 스크립트](stack/) |

## 팀원 접속 방법

1. 브라우저에서 대시보드를 연다. 포트 포워딩이나 AWS 콘솔 접속은 필요 없다.
2. 개인 Grafana 계정으로 로그인한다. 기존 팀원 네 명의 아이디는 Jenkins와 같고 비밀번호는 별도다. 처음 로그인하면 프로필에서 초기 비밀번호를 변경한다.
3. **Gateway 지표 수집**이 정상인지 확인한 뒤 **Redis 차단 키 조회**와 **공개 도메인 · 서비스 상태**를 본다. Gateway 지표가 끊기면 Redis 상태도 판단할 수 없다.

개발 서버 개요에는 9개 패널이 있고 기본 새로고침 간격은 15초다. 요청량과 HTTP 오류, 응답 시작까지 걸린 시간, Gateway의 CPU와 JVM 메모리도 확인할 수 있다.

| 권한 | 사용 범위 |
| --- | --- |
| 조직 관리자(`Admin`) | 팀원별 계정으로 조직의 대시보드, 데이터 소스, 멤버를 관리한다. |
| 서버 관리자 | 인프라 담당자가 서버 전체 설정과 계정을 관리한다. 공용 로그인에 사용하지 않는다. |

익명 열람과 자체 회원 가입은 꺼져 있다. 계정이 없거나 비밀번호를 분실하면 인프라 담당자에게 요청한다. 비밀번호와 토큰은 문서, 로그, 단체 채팅에 남기지 않는다.

[API 응답 성능](https://cog-monitor.duckdns.org/d/erp-api)에서 공개 경로의 DNS 조회, TCP 연결, TLS 협상, 첫 응답 대기 시간을 비교한다. 개발 서버에서 성공한 상태 점검만 표시한다. 그래프가 비면 먼저 서비스 상태와 수집 여부를 확인한다.

## 경보가 발생했을 때

외부 감시는 같은 주소에서 두 번 연속 실패하면 마지막 검사에서 확인한 실패 원인을 메일로 보낸다. DNS 오류라면 [조회 위치별 확인 방법과 배포 재개 절차](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/jenkins-deployment-recovery#dns-조회가-실패하면)를 따른다.

| 증상 | 확인할 곳 |
| --- | --- |
| Gateway 지표가 1분 이상 끊김 | 활성 슬롯과 `127.0.0.1:19091/actuator/prometheus` 응답을 확인한다. 내부 Nginx가 외부 요청과 같은 슬롯 설정을 읽는다. |
| Redis 조회가 실패하거나 Gateway 수집은 정상인데 Redis 지표만 누락된 상태가 45초 이상 지속 | Gateway 전용 계정의 연결과 차단 키 조회 권한을 확인한다. 15초마다 `EXISTS blocked:infra-check`를 실행하며 키가 없어도 명령이 성공하면 정상이다. |
| 특정 서비스만 1분 이상 실패 | 공개 도메인의 해당 `/health/서비스명`과 서비스 로그를 확인한다. 6개가 함께 실패하면 DNS, TLS와 Nginx도 확인한다. |
| 같은 Gateway 라우트에 속한 URL의 최근 5분간 5xx 합계가 3건 이상인 상태가 30초간 지속 | 사용자에게 응답 헤더의 `X-Request-Id`만 받아 [Gateway 로그에서 같은 요청 ID를 찾는다](logs/README.md#부품-조회가-503으로-실패했다면). 연동한 서비스에서도 같은 `requestId`로 조회한다. |

[경보 규칙](prometheus/alerts.yml)의 현재 상태는 Prometheus의 `/alerts`에서 확인한다. 응답 시간 패널은 Gateway가 응답을 시작할 때까지 걸린 시간을 보여 준다. 스트림을 열어 둔 시간은 제외한다.

## 알림이 늦을 때

[Outbox와 인앱 전달 현황](https://cog-monitor.duckdns.org/d/erp-outbox)에서 먼저 마지막 조회 시각과 서비스별 연결 상태를 본다. Outbox는 판매·구매·재고 서비스가 보내야 할 알림을 전송 전에 저장하는 곳이다. 발신이 늦은 경우와 알림 서비스가 접수한 뒤 전달에 실패한 경우는 따로 확인한다. [수신자 기준과 전송기 복구 절차](../outbox/README.md)에서 재시도 조건을 확인할 수 있다.

| 화면 표시 | 확인할 내용 |
| --- | --- |
| 미연결 | 발신 테이블이 없어 대기·실패 건수를 알 수 없다. 처음부터 테이블이 없던 서비스에는 장애 메일이 오지 않는다. |
| 조회 실패 | DB 접속 권한, 테이블 구조와 상태값을 확인한다. 조회에 실패하면 기존 건수를 숨긴다. |
| 조회 성공 | 대기 건수와 가장 오래 기다린 시간, 재시도 중인 건수와 최종 실패 건수를 확인한다. |
| 인앱 전달 실패 | 알림 서비스가 접수한 뒤 전달에 실패한 기록이다. 발신 테이블이 없어도 집계한다. |

| 경보 조건 | 지속 시간 | 먼저 확인할 곳 |
| --- | --- | --- |
| 대기 10건 이상 또는 최장 대기 5분 이상 | 2분 | 발행 작업이 실행 중인지, 알림 서비스가 응답하는지 확인한다. |
| 재시도 중인 건이 1건 이상 | 5분 | 마지막 전송 오류와 다음 시도 시각을 확인한다. |
| 최종 실패 또는 인앱 전달 실패가 각각 1건 이상 | 1분 | 실패한 단계의 로그와 재처리 가능 여부를 확인한다. |
| 수집이 끊기거나 마지막 조회 후 120초 초과 | 1분 | 수집기와 내부 Nginx를 확인한다. |
| DB 조회 오류 또는 최근 24시간 내 연결됐던 발신 테이블 사라짐 | 1분 | DB 연결과 최근 스키마 변경을 확인한다. |

[수집기](collectors/collect-outbox.sh)는 기존 서비스 계정으로 TLS 인증서를 검증하고 [읽기 전용 집계](collectors/outbox.sql)를 마친 뒤 30초간 대기한다. SQL 실행은 3초로 제한한다. 이벤트 본문과 사용자 정보는 내보내지 않는다.

- 판매·구매·재고 DB의 `public.notification_outbox` 또는 우선순위가 높은 `public.erp_outbox_monitor` 뷰에서 `status`, `created_at`, `attempt_count`를 읽는다. 다른 구조를 쓰면 해당 컬럼과 상태값을 제공하는 뷰가 필요하다.
- 대기는 `PENDING`, `PROCESSING`, `RETRY`, `RETRYING`을 포함한다. 재시도는 `RETRY`, `RETRYING`, 이미 시도한 `PENDING`이며 대기 건수와 중복된다. 최종 실패는 `FAILED`, `DEAD`, `DEAD_LETTER`다. 처리한 기록은 `SENT`, `PUBLISHED`, `SUCCEEDED`로 구분한다.
- 인앱 전달 실패는 알림 DB의 `notification_deliveries`에서 채널이 `INAPP`이고 상태가 `FAILED`인 전체 건수다. 실패가 이력으로 남으면 경보도 계속된다.

## 장애 메일을 받으려면

Prometheus가 [경보](prometheus/alerts.yml)를 판정하면 [Alertmanager](prometheus/alertmanager.yml)가 AWS SNS로 보낸다. 서울 리전의 `erp-dev-monitoring-alerts` 주제에서 개발 EC2 역할에 이 주제의 `sns:Publish` 권한을 부여한다. 수신자는 이메일 구독을 등록하고 AWS 확인 메일의 **Confirm subscription**을 한 번 누른다. 개인 주소와 AWS 키는 저장소에 적지 않는다.

첫 경보는 15초 대기 후 전송한다. 같은 그룹의 변경은 1분 간격으로 전달하고, 계속되는 경보는 4시간마다 반복한다. 장애와 해제 메일에는 한국 시간과 확인할 화면이 표시된다. 수집이 끊기거나 연결 이력이 24시간을 넘겨도 경보가 해제될 수 있으므로 **조회 성공**과 실제 건수를 함께 확인한다.

## 서버 지표와 장애 대응

[운영 절차](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/dev-operations)에서 디스크 확보, DB 복원과 경보 기준을 확인한다. [로그 수집](logs/README.md)은 허용한 필드만 저장한다. API 지연은 Gateway가 응답 헤더를 보낼 때까지의 시간이다. 최근 5분의 지연 구간별 요청 수로 p95와 p99를 추정한다. 표본이 적거나 10초를 넘긴 요청이 많을 때는 로그를 함께 확인한다.

- 관리자 환경에서 먼저 `python3 monitoring/aws/external-setup.py`로 서울 리전의 대상을 확인하고 `--apply`를 붙여 외부 감시를 시작한다. `/erp/monitoring/external-watch`에 결과가 들어온 뒤 [cloud-access.py](aws/cloud-access.py)와 [aws-alarms.py](aws/aws-alarms.py)를 같은 방식으로 적용한다. 개발 EC2와 RDS는 24시간 감시한다. Jenkins는 한국 시간 09시와 21시부터 각각 10분 동안 상태 전환을 기다린다. 09시 10분에 실행되지 않았거나 21시 10분에 중지되지 않았으면 알린다.
- Jenkins EC2의 `/opt/erp/monitoring`에 [jenkins-metrics.py](collectors/jenkins-metrics.py)를 복사한다. [systemd](systemd/)의 `jenkins-metrics.service`와 `jenkins-metrics.timer`를 `/etc/systemd/system`에 설치하고 `systemctl daemon-reload && systemctl enable --now jenkins-metrics.timer`를 실행한다. 1분마다 최근 완료된 빌드의 결과와 소요 시간, 서버 자원 수치만 Parameter Store의 `/erp/monitoring/jenkins`에 기록한다.
- 개발 EC2의 `/etc/erp-jenkins-instance`에는 Jenkins 인스턴스 ID 한 줄을 넣는다. 아래 설치 절차에서 `cloud-metrics.timer`와 로그 수집기를 함께 시작한다. Node Exporter는 루트 디스크와 같은 파일시스템의 전용 폴더를 읽고 cAdvisor는 시스템의 cgroup을 읽는다. 두 컨테이너에는 Docker 소켓을 연결하지 않는다.
- `deploy/images/erp-dev-image-cleanup.{service,timer}`를 개발 EC2의 `/etc/systemd/system`에 설치한다. `/opt/erp`에서 `. ./registry.env && python3 list-old-images.py "$DEV_ECR_REGISTRY"`로 대상을 검토하고 `systemctl daemon-reload && systemctl enable --now erp-dev-image-cleanup.timer`를 실행한다.
- 개발 서버에서 `cloud-install.sh`를 실행하면 클라우드 지표, DB 세션, 업무 조회, 모니터링 자체 점검, Redis 수집을 위한 타이머를 등록한다. 먼저 아래 전용 계정 파일과 DB 인증서, 로그 수집기를 준비한다. 서비스별 최대 연결은 6개, 최소 유휴는 2개다. DB 세션 수집기는 각 DB에 한 번씩 순서대로 연결하며 자기 자신을 집계에서 제외한다.
- 개발 DB의 자동 백업 보존 기간은 최소 1일이다. 백업이 꺼져 있으면 경보를 보낸다. 완료된 자동 스냅샷이 없거나 30시간을 넘긴 경우, 최근 복원 가능 시각이 없거나 1시간을 초과해 뒤처진 경우도 경보 대상이다. DB가 중지된 동안은 검사를 건너뛴다. 재기동 후 첫 1시간은 스냅샷과 복원 시각에 대한 경보를 유예하되, 두 조건이 충족되면 즉시 정상으로 판정한다. Grafana에서 마지막 검사 시각과 현재 상태를 함께 확인한다.
- 관리 환경에서 `python3 monitoring/aws/restore-check.py --install`로 월만 입력받는 전용 SSM 문서를 등록한다. `python3 monitoring/aws/restore-setup.py`로 확인한 후 `--apply`를 붙여 복원 일정과 정리 전용 일정을 설치한다. 2027년 1월부터 한국 시간 10~16시대에 서버와 DB가 준비되면 한 달에 한 번 비공개 임시 DB에 복원한다. 서비스별 테이블 읽기와 임시 DB 삭제를 확인한다. 상태는 `/erp/monitoring/restore-drill`에서 확인한다.

AWS 설정 스크립트의 `OWNER`에는 이전 파일 경로가 남아 있다. 이미 설치한 IAM 역할과 감시 규칙의 소유권을 확인하는 문자열이므로 파일을 옮겨도 그대로 유지한다.

## 부품과 알림 지표 확인

[배포 파일 준비](#배포-파일-준비)를 마친 뒤 개발 EC2의 `/opt/erp`에서 확인한다.

1. [`/opt/erp/monitoring/prepare-app-metrics.sh`](prometheus/prepare-app-metrics.sh)를 실행한 뒤 부품과 알림을 차례로 배포한다. 이 스크립트는 기존 키를 유지하며 앱과 수집기의 키가 다르면 중단한다.
2. [`/opt/erp/monitoring/activate.sh`](stack/activate.sh)로 수집기를 적용한다. Prometheus가 키 파일을 읽어 `X-Metrics-Key`를 붙인다. 호스트의 `127.0.0.1:19116`에서 고정된 두 경로만 내부 라우터를 거쳐 현재 슬롯으로 전달한다. 두 업무망은 Docker 내부망이므로 호스트에서 접속할 수 있도록 수집 프록시만 별도 브리지에 연결한다. 배포 후 서버에서 키 없이 `curl -i http://127.0.0.1:19116/item`을 실행하면 403이 나와야 한다. 연결이 거절되면 `docker port erp-monitoring-app-metrics-1`에서 바인딩을 확인한다.
3. [`/opt/erp/monitoring/verify.sh`](stack/verify.sh)로 두 서비스의 DB 연결 대기, 알림 연결 수와 전송기 3개의 마지막 조회 시각을 확인한다. `up{job="application"}`이 0이면 라우터와 인증 설정을 확인한다. 결과 자체가 비면 Prometheus 수집 설정을 먼저 본다.

[알림 지연과 DB 연결 대기](https://cog-monitor.duckdns.org/d/erp-delivery)에서 DB 저장과 SSE 변경 신호를 따로 확인한다. 연결이 없으면 변경 조회가 멈추고, 새 이벤트가 없으면 지연 시간은 비어 있다. 전송 성공은 서버가 신호를 썼다는 뜻이다. 브라우저가 실제로 목록을 갱신한 시각까지 측정하지 않는다.

## 메일이 왔을 때

| 증상 | 우선 확인할 곳 |
| --- | --- |
| 업무 점검 두 번 연속 실패 | API 화면의 실패 항목과 로그인 보류 여부. 계정 오류를 해소한 뒤 해당 계정 파일을 갱신한다. |
| API가 느림 | 5분간 요청이 100건 이상인 경로에서 p95가 1초 또는 p99가 2.5초를 넘은 상태가 3분간 지속됐는지 확인한다. |
| Redis 경보 | 메모리와 연결 수가 상한의 80% 이상인지, 쓰기 거부 오류가 발생했는지 확인한다. |
| 외부 점검 결과가 없음 | Lambda 실행 기록과 CloudWatch의 `ERPDev-ExternalWatch` 경보를 확인한다. |
| 정기 복원 실패 | 임시 DB가 삭제됐는지 확인한다. 소유권이 충돌하면 임의로 삭제하지 않고 버전과 태그를 대조한다. |

## 사용료와 이미지

관리 환경에서 승인된 수신 주소를 `ERP_BUDGET_EMAIL`에 설정하고 `python3 monitoring/aws/cost-budget.py`로 확인한다. `--apply`는 확인된 수신자가 일치할 때만 계정 전체의 크레딧 적용 전 월 80달러 예산을 생성한다. 64달러와 80달러를 초과하면 메일을 보낸다. 자동 중지 동작은 없다.

개발 EC2에서 `python3 /opt/erp/ecr-retention.py --export-pins`로 현재 배포와 복구에 필요한 이미지 식별자를 수집한다. 15분 안에 관리자 환경에서 `python3 deploy/images/ecr-retention.py --pins <파일>`로 정리 후보를 조회한다. 태그가 있거나 최근 31일 안에 올리거나 가져온 이미지, 여러 플랫폼을 묶는 이미지가 참조하는 파일과 복구용 이미지는 보호한다. 배포 정보가 불완전하면 해당 서비스는 보류한다. 이 명령은 삭제하지 않는다.

## 배포 후 사용자 검증

개발 EC2의 `/opt/erp/smoke-headers`에서 계정 파일을 읽는다. 파일은 root만 읽을 수 있게 하고 Git이나 배포 로그에 넣지 않는다.

- `auth-profile-login.json`은 일반 직원 전용이다. 내 정보가 로그인한 사번과 일치하고 역할이 `HQ_STAFF`, 상태가 `ACTIVE`인지 검사한다.
- `auth-admin-login.json`은 관리자 사용자 목록 조회에 쓴다. 로그인 역할이 `ADMIN`이고 첫 페이지의 사용자 데이터가 올바른지 확인한다.
- Auth와 Gateway 배포에는 두 파일이 모두 필요하다. 파일이 없거나 비밀번호 변경 대상이면 배포 검사가 실패한다. 기존 `auth-login.json`과 `procurement-login.json`은 다른 도메인 조회에 계속 사용한다.

## 운영자용 내부 접속

개발 EC2의 [Nginx](nginx/nginx-grafana.conf)는 모니터링 도메인의 HTTPS 요청을 Grafana(`127.0.0.1:13000`)로 전달한다. Grafana는 [서버 내부 데이터 소스](provisioning/datasources/prometheus.yaml)를 통해 Prometheus를 조회한다.

Prometheus(`19090`), Gateway·Outbox 지표(`19091`), Alertmanager(`19093`), 상태 점검 도구(`19115`)는 EC2 내부에서만 접근한다. Prometheus의 경보를 직접 확인할 때만 AWS 세션 권한으로 아래 명령을 실행하고 [로컬 경보 화면](http://127.0.0.1:19090/alerts)을 연다.

```sh
aws ssm start-session --target "$ERP_DEV_INSTANCE_ID" \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["19090"],"localPortNumber":["19090"]}'
```

서버 관리자의 초기 암호 파일은 최초 설치 시 `/opt/erp/.monitoring/grafana-password`에 생성된다. [검증 스크립트](stack/verify.sh)도 이 파일로 인증하므로 서버 관리자 암호를 변경할 때는 파일도 함께 갱신한다. 팀원의 개인 비밀번호 변경은 검증에 영향을 주지 않는다.

## 배포 파일 준비

저장소에서는 용도별로 파일을 관리한다. 서버에서는 Compose의 파일 연결, systemd 실행 경로, RDS 복원 점검이 모두 `/opt/erp/monitoring`의 기존 파일명을 사용한다. 저장소 루트에서 [stage.sh](stage.sh)로 배포할 디렉터리를 만든다.

```sh
work=$(mktemp -d)
sh monitoring/stage.sh "$work/monitoring"
```

생성된 `$work/monitoring/`의 내용을 개발 EC2의 `/opt/erp/monitoring/`에 복사한다. `dashboards/`와 `provisioning/`은 하위 디렉터리를 유지한다. 설치·검증 명령은 서버에 복사한 디렉터리에서 실행한다. 기존 디렉터리를 대상으로 지정하면 준비 스크립트가 중단된다.

## 최초 설치와 검증

1. [배포 파일](#배포-파일-준비)과 같은 버전의 `compose.dev.yaml`을 개발 EC2의 `/opt/erp`에 반영한다. Jenkins에서 같은 커밋의 Gateway를 배포한다.
2. 위의 SNS 주제와 권한, `/opt/erp/.env`의 판매·구매·재고·알림 DB 주소와 비밀번호를 확인한다. [준비 스크립트](prometheus/prepare-alerting.sh)는 인스턴스 역할로 계정 번호를 조회하고 RDS 인증서 묶음을 준비한다. 슬롯 전환이 끝난 뒤 서버에서 관리자 권한으로 아래 명령을 실행한다. 모니터링 컨테이너만 재생성하고 기존 데이터 볼륨을 유지한다.
3. [verify.sh](stack/verify.sh)가 출력한 대시보드 수와 패널 수를 배포한 버전과 비교한다. 대시보드 수는 [JSON 파일](dashboards/) 개수로, 패널 수는 각 파일의 최상위 `panels` 배열 길이를 더해 확인한다. 경보 규칙, Alertmanager, Redis 조회와 6개 서비스가 통과했는지 확인한다. 발신 테이블 연결 여부와 인앱 실패 건수는 별도로 출력한다. 새 서버라면 다음 절의 HTTPS 설정도 진행한다.

```sh
cd /opt/erp/monitoring
./activate.sh
./verify.sh
```

설치 전에는 저장소 루트에서 `sh ci/monitoring/check-monitoring.sh`로 수집 설정과 경보 규칙을 검사할 수 있다. 모니터링만 중지할 때는 같은 서버 디렉터리에서 `GRAFANA_PASSWORD_FILE=/opt/erp/.monitoring/grafana-password docker compose --env-file /opt/erp/.env stop`을 실행한다.

## Grafana HTTPS 설정과 갱신

1. DuckDNS에서 `cog-monitor.duckdns.org`가 `cog-erp.duckdns.org`와 같은 개발 EC2를 가리키는지 확인한다. 보안 그룹에는 HTTP와 HTTPS만 허용한다.
2. Grafana 버전을 바꿀 때는 기존 Compose 파일과 Grafana 데이터 볼륨을 백업한다. 해당 커밋에서 만든 [배포 파일](#배포-파일-준비)을 반영하고 아래 명령을 실행한다. Grafana만 갱신하므로 전체 설치 스크립트를 다시 실행할 필요가 없다.
3. HTTPS 로그인과 패널 조회를 확인한다. 인증서는 기존 `erp-cert-renew.timer`가 갱신한다. 장애 시 스크립트가 복원하는 범위는 모니터링용 Nginx 설정이다. 버전까지 되돌릴 때는 Grafana만 멈추고 백업한 파일과 볼륨을 함께 복구한다.

```sh
cd /opt/erp/monitoring
./setup-https.sh
./verify.sh
```

## 용량과 한계

기본 모니터링 컨테이너 7개와 로그 수집 컨테이너 2개의 메모리 제한 합계는 1,644 MiB다. Prometheus 보존 기간은 최대 48시간이며 블록 용량은 450 MB를 목표로 한다. 쓰기 로그(WAL), 현재 수집 중인 데이터, 이미지와 Grafana 저장 공간도 고려한다. `df -h /`와 `docker stats --no-stream`으로 실제 여유를 확인한다.

서비스와 같은 개발 EC2에 있으므로 인스턴스가 멈추면 이 대시보드도 함께 멈춘다. 인스턴스 중단 감지는 외부 상태 점검이 필요하다.

## 개발 서버 검증 기록

2026년 12월 15일에 [HTTPS 설정 변경](https://github.com/Hyundai-Autoever-4th-ERP/infra/pull/61)을 배포하고 다음 항목을 확인했다.

| 항목 | 확인 결과 |
| --- | --- |
| 외부 접속 | 포트 포워딩을 종료한 뒤 Chrome에서 로그인 화면이 열렸다. HTTP 요청은 HTTPS로 전환됐다(`308`). |
| 권한과 세션 | 팀원 4명과 서버 관리자 1명 모두 로그인 후 패널 9개를 조회했다. 로그아웃한 세션의 사용자 조회는 `401`을 반환했다. |
| 지표와 접근 제한 | Grafana에서 6개 서비스의 정상 상태를 확인했다. 외부에서 모니터링 도메인의 `/metrics`와 `/api/v1/query`로 요청하면 `404`를 반환했다. |
| 인증서 | `erp-cert-renew.timer`가 활성화돼 있고 Grafana 인증서 갱신 모의 실행이 통과했다. |
