# 현대파츠 ERP 인프라

## 프로젝트 소개

현대파츠는 자동차 부품을 구매해 본사 창고에 입고하고, 본사가 출고한 부품을 지점에서 수령하기까지의 과정을 관리하는 ERP입니다.

인증·부품·재고·구매·판매·알림을 각각 배포할 수 있도록 서비스를 나눴습니다. 이 저장소에서 여섯 서비스의 공통 진입점인 API Gateway와 배포 파이프라인, 모니터링, 부하 테스트 환경을 관리합니다.

[ERP 화면](https://erp-frontend-pi-gray.vercel.app) · [통합 Swagger](https://cog-erp.duckdns.org/swagger-ui/index.html) · [인프라 위키](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki) · [Jenkins](https://cog-jenkins.duckdns.org/) · [Grafana](https://cog-monitor.duckdns.org/d/erp-dev)

개발 API 기본 주소는 `https://cog-erp.duckdns.org`입니다. 루트 경로(`/`)는 404를 반환하므로 API를 실행할 때는 통합 Swagger를 사용합니다.

[로컬 실행](#로컬-개발-환경) · [작업별 파일 위치](#저장소에서-작업할-위치) · [로컬 테스트](ci/README.md#로컬에서-다시-확인하기) · [성능 비교](#주요-검증-및-성능-개선-결과) · [배포와 복구](#배포와-복구) · [장애 확인](#모니터링과-장애-대응)

## 시스템 아키텍처

개발 EC2 한 대(`m7i-flex.large`, 8 GiB)에서 Gateway와 여섯 업무 서비스를 실행합니다. 각 서비스에는 두 실행 환경(Blue·Green 슬롯)이 있습니다. 배포할 때는 새 버전을 대기 슬롯에서 먼저 검사한 뒤 Nginx가 요청을 보낼 곳을 바꿉니다. Jenkins는 별도 EC2에서 실행합니다.

### 브라우저에서 부품 목록을 조회할 때

```mermaid
flowchart TD
    web["ERP 화면 · Vercel"] -->|"/api 요청 전달"| host
    docs["통합 Swagger"] -->|HTTPS| host
    subgraph ec2["개발 EC2"]
        host["외부 Nginx"] --> gw["API Gateway"]
        gw -->|경로별 전달| router["내부 Nginx · domain-router"]
        gw -->|계정 차단 여부 조회| redis[("Redis")]
        router --> auth["Auth · 인증"]
        auth -->|토큰과 차단 키 관리| redis
        router --> item["Item · 부품"]
        router --> inv["Inventory · 재고"]
        router --> proc["Procurement · 구매"]
        router --> sales["Sales · 판매"]
        router --> notif["Notification · 알림"]
    end
    auth & item & inv & proc & sales & notif --> db[("RDS PostgreSQL · 서비스별 DB 6개")]
```

1. 로그인 요청은 Gateway와 내부 Nginx를 거쳐 Auth로 갑니다.
2. 로그인한 직원이 `GET /api/items`를 요청하면 Gateway가 액세스 토큰을 검증하고 Redis에서 계정 정지 여부를 확인합니다.
3. Gateway가 `/api/v1/items`로 경로를 바꾸면 내부 Nginx가 현재 요청을 받는 Item 슬롯으로 전달합니다. Item이 조회 권한을 확인하고 부품 DB에서 목록을 읽습니다.

<details>
<summary>계정 정지 후 기존 토큰으로 요청하면 어떻게 되나요?</summary>

Auth는 Redis의 `refresh:{사용자 ID}`에 보관한 리프레시 토큰 해시를 지우고, `blocked:{사번}` 키를 액세스 토큰 유효 시간(기본 10분)만큼 유지합니다. 정지를 해제하면 차단 키만 삭제합니다.

Gateway는 정지 계정의 요청에 `403 ACCOUNT_SUSPENDED`를 반환합니다. Redis에 연결할 수 없거나 조회 시간이 초과되면 `503 AUTH_UNAVAILABLE`을 반환합니다. 로그인·재발급 POST 요청과 헬스체크는 이 검사를 거치지 않습니다.

Auth와 Gateway는 두 슬롯 모두 같은 Redis에 연결합니다. Gateway 계정은 `blocked:*`에 대한 `EXISTS`만 실행할 수 있습니다. [Redis 권한 분리와 검증](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/gateway-redis-acl)

</details>

### 서비스에서 부품을 조회하거나 알림을 보낼 때

```mermaid
flowchart LR
    common["Auth · 재고 · 구매 · 판매"] -->|공통망| router["내부 Nginx"]
    callers["판매 · 구매 · 재고"] -->|부품 조회망| router
    callers -->|업무 변경과 이벤트 기록| outbox[("각 서비스 DB의 Outbox")]
    outbox --> relay["서비스별 알림 전송기"]
    relay -->|발신자별 알림망| router
    router -->|공통망| targets["Auth · 재고 · 구매 · 판매"]
    router -->|부품 조회망| item["Item"]
    router -->|알림망| notify["Notification"]
```

- **부품 조회**는 응답을 기다립니다. 판매 서비스가 직원의 Bearer 토큰으로 `http://erp-item:8082`에 요청하면 내부 Nginx가 현재 Item 슬롯으로 연결합니다.
- **알림 전송**은 주문 처리와 따로 진행합니다. 예를 들어 주문을 승인하면 판매 DB에 승인 이벤트를 남기고, 전송기가 발신 서비스 이름을 `sub`에 담은 토큰으로 알림 서비스를 호출합니다. 내부 발송 API는 Gateway에 공개하지 않습니다.

[서비스별 호출 경로와 권한](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-architecture) · [알림 재전송과 중복 처리](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/notification-retry)

## 주요 검증 및 성능 개선 결과

### 주문·재고·알림 연동

2026년 12월 17일 개발 서버에서 구매 입고부터 지점 수령까지 주문번호로 재고 이동과 알림을 대조했습니다. 완료된 업무 4건을 다시 요청해도 재고와 알림은 중복 기록되지 않았습니다. 발송 기록 14건에 대해 지정한 테스트 수신자들이 예상한 알림 20건을 모두 받았습니다. [통합·인수 테스트 결과](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/integration-acceptance-test)

### 250명 부하 테스트

**전체 업무 API의 p95가 37.53ms에서 32.77ms로 12.7% 줄었습니다.** p95는 전체 요청의 95%가 응답을 받는 데 걸린 시간입니다.

2026년 12월 21일 같은 AWS 전용 환경에서 최초 버전과 최종 버전을 번갈아 세 번씩 실행했습니다. 매회 같은 초기 데이터로 시작해 본사 50명과 지점 200명이 10분간 접속을 유지했습니다. 아래 값은 회차별 p95 세 개의 중앙값이며, 단축률은 반올림 전에 계산했습니다.

| 업무 | 최초 p95 | 최종 p95 | 단축률 |
| --- | ---: | ---: | ---: |
| **전체 업무 API** | **37.53ms** | **32.77ms** | **12.7%** |
| 부품 목록 | 17.80ms | 13.82ms | 22.3% |
| 재고 조회 | 36.38ms | 30.44ms | 16.3% |
| 판매 승인 | 66.55ms | 55.90ms | 16.0% |
| 본사 출고 | 49.77ms | 41.96ms | 15.7% |
| 지점 수령 | 52.10ms | 43.63ms | 16.3% |
| 알림 목록 (별도 측정) | 83.95ms | 32.29ms | 61.5% |

전체 업무 API에는 k6가 보낸 업무 요청만 포함합니다. 알림 목록과 브라우저 화면은 따로 측정했습니다.

- **주문번호 충돌**은 최초 16건(판매 13건, 구매 3건)에서 최종 0건으로 줄었습니다. 접속 인원이 늘고 줄어드는 구간을 포함해 버전별로 21분씩 세 번의 결과를 합산했습니다.
- **알림 목록 조회**는 실시간 연결 유지 시간을 25초에서 120초로 늘리고 변경 신호를 분산한 뒤 39.0% 줄었습니다. 250명 유지 구간의 10분당 조회 횟수 중앙값은 최초 12,226건, 최종 7,462건입니다.
- **부품 화면 표시** p95는 478.19ms에서 540.44ms로 13.0% 늘었습니다. API 요청 전 대기가 길어졌고, 다른 화면과 거의 동시에 열 때 지연이 집중됐습니다. 브라우저 자원 경쟁이 원인인지는 추가 확인이 필요합니다. [화면 지연 분석](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/business-load-test-results#부품-api는-빨라졌는데-화면은-왜-더-걸렸을까)

[부하 테스트 계획](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/business-load-test-plan) · [측정 결과와 병목 분석](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/business-load-test-results) · [AWS 재현 방법](performance/business/aws/README.md#12월-21일-교차-검증)

## 기술 선택 이유

| 해결할 문제 | 선택과 이유 |
| --- | --- |
| 서비스별 주소와 인증 처리 | **Spring Cloud Gateway**에서 공개 경로와 JWT 검증을 통합해 프론트가 하나의 주소로 요청합니다. |
| 배포 중 내부 호출과 복구 | **내부 Nginx와 블루·그린 배포**로 호출 주소는 고정하고 문제가 생기면 이전 슬롯으로 되돌립니다. |
| 로그인 이후 계정 정지 | **Redis**에서 차단 키를 확인해 토큰이 만료되기 전에도 접근을 막습니다. [두 방식 비교](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/gateway-blocklist-benchmark) |
| 알림 전송 실패 | **Outbox**에 남긴 이벤트를 재전송해도 같은 수신자의 알림이 중복 저장되지 않도록 합니다. |
| 개발 DB 운영 비용 | **RDS PostgreSQL 한 대**에서 서비스별 DB와 계정을 분리해 인스턴스 비용을 줄입니다. |
| 빌드와 배포 절차 중복 | **Jenkins Shared Library**로 여섯 서비스의 공통 절차를 한곳에서 관리합니다. |
| 배포 전후의 장애 추적 | **Prometheus와 Grafana**에서 응답 시간, 오류율, 자원 사용량을 배포 시각과 함께 확인합니다. |

## 서비스와 저장소 구성

### 서비스별 주소

공개 경로는 통합 Swagger 기준입니다. 마지막 열은 개발 서버의 내부 네트워크에서 연결할 수 있는 범위입니다. 실제 호출에는 대상 API의 권한이 필요합니다.

| 저장소 | 대표 공개 경로 | 내부 주소 | 연결 가능한 업무 서비스 |
| --- | --- | --- | --- |
| [인증](https://github.com/Hyundai-Autoever-4th-ERP/erp-auth) | `/api/auth`, `/api/users` | `erp-auth:8081` | 재고·구매·판매 |
| [부품](https://github.com/Hyundai-Autoever-4th-ERP/erp-item) | `/api/items` | `erp-item:8082` | 판매·구매·재고 |
| [재고](https://github.com/Hyundai-Autoever-4th-ERP/erp-inventory) | `/api/inventory` | `erp-inventory:8083` | 인증·구매·판매 |
| [구매](https://github.com/Hyundai-Autoever-4th-ERP/erp-procurement) | `/api/vendors`, `/api/purchase-orders` | `erp-procurement:8084` | 인증·재고·판매 |
| [판매](https://github.com/Hyundai-Autoever-4th-ERP/erp-sales) | `/api/sales-orders` | `erp-sales:8085` | 인증·재고·구매 |
| [알림](https://github.com/Hyundai-Autoever-4th-ERP/erp-notification) | `/api/notifications` | `erp-notification:8086` | 판매·구매·재고 전송기 |

공급사·발주·판매 주문·부품·알림 경로는 Gateway가 `/api/`를 `/api/v1/`로 바꿔 전달합니다. 기존 클라이언트도 `/api/v1/...`을 계속 사용할 수 있습니다. 등록 응답의 `Location` 헤더는 요청한 주소 형식을 따릅니다.

<details>
<summary>개발 서버의 도메인과 HTTPS 설정</summary>

DuckDNS에서 각 도메인은 해당 EC2의 고정 IP를 가리킵니다. 개발 EC2의 Nginx는 호스트 이름으로 Gateway와 Grafana를 구분합니다. 각 EC2의 Certbot 타이머가 인증서를 갱신합니다.

| 용도 | 호스트 | 서버 설정 |
| --- | --- | --- |
| API · Swagger | `cog-erp.duckdns.org` | [`/etc/nginx/conf.d/zz-cog-erp.conf`](deploy/nginx/cog-erp.conf) |
| Grafana | `cog-monitor.duckdns.org` | [`/etc/nginx/conf.d/zz-cog-monitor.conf`](monitoring/nginx/setup-https.sh) |
| Jenkins | `cog-jenkins.duckdns.org` | [`/opt/erp-jenkins-edge/zz-cog-jenkins.conf`](deploy/nginx/cog-jenkins.conf) |

</details>

### 저장소에서 작업할 위치

| 작업 | 먼저 볼 곳 |
| --- | --- |
| API 경로·CORS·인증 변경 | [Gateway 설정](api-gateway/src/main/resources/application.yml) · [인증, 경로 변환, 요청 추적](api-gateway/) · [변경 후 테스트](api-gateway/README.md#변경-후-확인) |
| 빌드 실패 원인 확인 | [CI 검사별 실행 방법](ci/README.md#로컬에서-다시-확인하기) · [Gateway](ci/gateway/) · [배포](ci/deploy/) · [모니터링](ci/monitoring/) · [AWS](ci/aws/) · [SQL](ci/sql/) |
| 배포·복구와 서버 설정 | [배포 중단 시 복구](#배포가-멈췄을-때) · [배포 파일 준비](deploy/README.md#서버에-설치할-파일-준비) · [서버 초기 설정](deploy/bootstrap/) · [Nginx](deploy/nginx/) · [이미지 정리](deploy/images/) · [진단](deploy/diagnostics/) |
| Jenkins 공통 절차 변경 | [초기 설정](jenkins/) · [서비스 파이프라인](vars/erpService.groovy) · [빌드·배포 스크립트](resources/erp/) |
| 장애 원인 확인 | [경보별 확인 순서](monitoring/README.md#경보가-발생했을-때) · [요청 ID로 로그 찾기](monitoring/logs/README.md#부품-조회가-503으로-실패했다면) · [지표 수집과 대시보드 설정](monitoring/README.md#작업별-파일-위치) |
| 알림 발송과 재시도 확인 | [알림 지연 확인](monitoring/README.md#알림이-늦을-때) · [Outbox 전송 실패 확인](outbox/README.md#실패-확인) · [수신자 조회](outbox/recipients.sql) |
| 부하 테스트 재현 | [로컬 준비 사항](performance/business/README.md#실행-전-확인) · [실행 순서](performance/business/README.md#준비와-실행) · [시나리오](performance/business/scenarios/) · [지표 수집](performance/business/metrics/) · [결과 분석](performance/business/analysis/) · [AWS 환경](performance/business/aws/) |
| 컨테이너·DB 설정 확인 | [로컬](compose.yaml) · [개발 서버](compose.dev.yaml) · [블루·그린 슬롯](compose.blue-green.yaml) · [로컬 DB 초기화](postgres/init.sql) |

## 로컬 개발 환경

이 저장소의 `compose.yaml`에는 Gateway와 PostgreSQL만 있습니다. **로그인 연동**에는 Auth 저장소의 DB와 Redis를 사용합니다. **전체 업무를 실행**하려면 나머지 다섯 서비스와 프론트도 각 저장소에서 실행해야 합니다.

### Auth와 Gateway 연결

JDK 25, Docker와 Compose 플러그인, Git, OpenSSL을 준비합니다. 이미 두 저장소를 같은 폴더 아래에 받았다면 복제 명령 두 줄을 건너뜁니다.

```bash
git clone https://github.com/Hyundai-Autoever-4th-ERP/infra.git
git clone https://github.com/Hyundai-Autoever-4th-ERP/erp-auth.git
cd erp-auth
export JWT_SECRET="$(openssl rand -hex 32)"
docker compose up -d
(cd ../infra && docker compose up -d --build gateway)
./gradlew bootRun
```

위 명령은 같은 터미널에서 순서대로 실행합니다. `JWT_SECRET`은 두 서비스에서 같은 값을 사용해야 하며 최소 길이는 32바이트입니다. 로컬 전용으로 한 번만 생성하고 저장소에 기록하지 않습니다. 새 키를 만들었다면 Gateway와 Auth를 모두 다시 시작합니다.

Auth가 기동되면 다른 터미널에서 `curl -fsS http://localhost:8080/health/auth`를 실행해 `UP`을 확인합니다. 이후 비밀번호 변경을 마친 로컬 계정으로 아래 요청을 순서대로 보냅니다.

```http
POST /api/auth/login HTTP/1.1
Host: localhost:8080
Content-Type: application/json

{"employeeNumber":"<로컬 사번>","password":"<로컬 비밀번호>"}
```

```http
GET /api/users/me HTTP/1.1
Host: localhost:8080
Authorization: Bearer <로그인 응답의 data.accessToken>
```

내 정보에 로그인한 사번이 반환되면 토큰 검증과 Redis 차단 조회를 거쳐 Auth까지 연결된 것입니다. `passwordChangeRequired`가 `true`인 계정은 비밀번호를 변경하기 전까지 내 정보 조회가 403으로 거절될 수 있습니다.

<details>
<summary>포트와 네트워크 문제, 종료 순서, PostgreSQL 단독 실행</summary>

- 호스트에서 실행하는 Auth(`8081`)는 PostgreSQL `localhost:15431`과 Redis `localhost:16379`에 연결합니다. Redis 호스트 포트를 바꾸면 Auth의 `SPRING_DATA_REDIS_PORT`도 맞춥니다.
- Gateway(`8080`)는 `host.docker.internal:8081`로 Auth를 호출하고, `erp-auth_default` 네트워크에서 `redis:6379`에 연결합니다. Auth를 `docker compose -p my-auth up -d`로 시작했다면 Gateway 실행 전에 `export AUTH_REDIS_NETWORK=my-auth_default`를 설정합니다.
- 종료할 때는 `bootRun`을 중단한 뒤 `infra`에서 `docker compose rm -sf gateway`를 실행합니다. 그다음 `erp-auth`에서 `docker compose down`을 실행합니다.
- **공통 PostgreSQL만 필요할 때**는 `infra`에서 `docker compose up -d postgres`를 실행합니다. 기본 포트는 `5432`이며 빈 데이터 볼륨에서 처음 시작할 때 [서비스별 DB와 계정](postgres/init.sql)을 만듭니다. 이 명령으로 업무 서비스와 테스트 계정까지 생성되지는 않습니다.

</details>

## 배포와 복구

### Jenkins CI/CD 실행

- **도메인 자동 배포** · `DEV_INSTANCE_ID`가 설정되어 있으면 `main` 빌드 성공 후 [공통 파이프라인](vars/erpService.groovy)이 개발 서버에 배포합니다. 같은 서비스·서버에서 이미 배포한 커밋은 기본적으로 건너뜁니다. [커밋별 배포 이력 처리](resources/erp/deploy-dev-once.sh)
- **Gateway와 도메인 수동 배포** · [Jenkins의 erp-dev-release](https://cog-jenkins.duckdns.org/job/erp-dev-release/)에서 아래 값을 지정합니다. Gateway는 `infra`의 `main` 빌드가 성공한 뒤 이 작업으로 배포합니다.

| 배포 대상 | `SERVICE` | `REVISION`에 넣을 40자리 커밋 SHA |
| --- | --- | --- |
| 업무 서비스 | 해당 서비스명 | 해당 저장소의 `develop`에 포함된 커밋 |
| Gateway | `api-gateway` | `infra`의 `main` 또는 `develop`에 포함된 커밋 |

### 블루·그린 전환과 배포 확정

여섯 업무 서비스는 임시 PostgreSQL에서 Gradle 테스트와 빌드를 진행합니다. Jenkins는 이미지를 Amazon ECR에 올리고 [AWS Systems Manager(SSM)로 배포 명령](resources/erp/deploy-dev.sh)을 보냅니다. 개발 서버에서는 한 번에 한 서비스만 전환합니다.

1. **전환 전**에 새 슬롯을 기동하고 API를 검사합니다. 통과하면 Nginx가 새 요청을 해당 슬롯으로 보냅니다.
2. **전환 직후**에 공개 HTTPS 경로로 요청해 응답과 슬롯을 확인합니다. 검사에 실패하면 이전 슬롯으로 복원하고 다시 검사합니다. 단, DNS 조회 실패로 응답을 확인할 수 없다면 두 슬롯을 유지하고 배포 확정을 보류합니다.
3. **Gateway 배포**에서는 Jenkins가 [로그인 CORS 사전 요청](ci/gateway/check-cors.cjs)과 [Swagger 실행](ci/gateway/check-swagger.cjs)을 차례로 검사합니다. 두 검사가 모두 통과해야 배포를 확정합니다.
4. **확정 시** 기존 Nginx 연결 처리가 끝나면 이미지 식별값(digest)을 기록하고 이전 슬롯을 중지합니다.

<details>
<summary>슬롯 확인, CORS와 Swagger 검사 기준</summary>

**슬롯 전환 직후**에는 Nginx의 이전 프로세스가 잠시 응답할 수 있습니다. [배포 스크립트](deploy/blue-green.py)는 설정을 다시 불러온 뒤 250ms 기다립니다. Gateway는 Swagger 화면, 업무 서비스는 각 서비스의 API 문서에 250ms 간격으로 새 연결을 열어 GET 요청을 보냅니다.

- HTTP 200과 대상 슬롯이 **3회 연속** 확인되면 로그인과 업무 조회를 시작합니다. 이전 슬롯이 응답하거나 502·503·504 또는 일시적인 연결 오류가 발생하면 연속 횟수를 초기화하고 1초 뒤에 다시 확인합니다. 첫 요청을 포함해 최대 15회까지 시도합니다.
- [슬롯 헤더 검사](deploy/slot_check.py)는 공개 문서와 업무 API에 동일하게 적용합니다. 검사 대상의 헤더는 하나여야 하며 값은 `blue` 또는 `green`이어야 합니다. HTTP 200인데 헤더가 없거나 중복되거나 값이 잘못되면 즉시 실패합니다.
- 업무 요청이 다른 슬롯에서 처리되면 검사를 중단합니다. 응답을 받은 로그인 POST는 재시도하지 않습니다. 로그에서 요청 메서드·경로, 기대 슬롯과 실제 슬롯, 헤더 개수, 요청 ID를 확인할 수 있습니다.

개발 서버의 배포 도구를 갱신할 때는 `blue-green.py`, `check-dev-api.sh`, `slot_check.py`, `enable-dev-blue-green.sh`를 같은 커밋에서 가져와 `/opt/erp`에 함께 둡니다.

**DNS 조회 실패**가 발생하면 공개 API 요청은 1초 간격으로 최대 3회 시도합니다. 슬롯 확인 중에는 15회 한도 안에서 DNS 실패가 3회 쌓이면 멈춥니다. Jenkins의 CORS와 Swagger 검사는 DNS 오류가 난 요청을 0.5초, 1초 뒤에 재시도합니다. [DNS 복구 후 배포 이어가기](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/jenkins-deployment-recovery#dns-조회가-실패하면)

**CORS 검사**는 공개 Swagger의 응답 슬롯을 기준으로 세 출처의 `OPTIONS /api/auth/login` 요청을 재현합니다. 이 검사에는 계정 정보나 쿠키를 보내지 않습니다.

| 요청 출처 | 통과 조건 |
| --- | --- |
| [프론트 고정 주소](https://erp-frontend-pi-gray.vercel.app) · [develop 미리보기](https://erp-frontend-git-develop-heui-jeong-wu.vercel.app) (Vercel 로그인 필요) | 각각 2xx, 요청 출처와 일치하는 허용 주소, 인증 정보 허용, `POST`와 `Content-Type` 허용 |
| 미등록 주소 `https://erp-cors-denied.vercel.app` | 403, `Access-Control-Allow-*` 헤더 없음 |

- 연결 오류와 502·503·504는 해당 요청만 0.5초, 1초 뒤에 다시 보냅니다. 최초 요청을 포함해 최대 3회, 시도당 8초로 제한합니다.
- 세 응답이 모두 Swagger와 같은 슬롯에서 2xx 또는 403으로 왔고 허용·차단 조건을 어기면 이전 슬롯으로 복원합니다. 응답이 없거나 슬롯이 다르거나 302·401·500처럼 판정할 수 없는 응답이 하나라도 있으면 확정을 보류합니다.
- Jenkins **Console Output**의 `CORS` 행에는 시작 시각(UTC), 시도 번호, 연결 단계, 소요 시간(ms), 상태 코드, 슬롯과 요청 ID가 남습니다. 응답을 받지 못하면 네트워크 오류 코드를 확인합니다.

**Swagger 검사**는 본사 직원으로 로그인한 뒤 브라우저에서 공급사·발주·판매 주문·부품·알림 목록을 실행합니다. [배포 판정 스크립트](ci/gateway/check-gateway-release.sh)가 이전 슬롯으로 복원하면 CORS와 Swagger를 다시 검사합니다.

</details>

### 배포가 멈췄을 때

먼저 Jenkins **Console Output**에서 기존 SSM 명령의 결과를 확인합니다. Jenkins가 대기를 끝낸 뒤에도 EC2에서는 배포가 진행 중일 수 있습니다.

<details>
<summary>도메인 자동 배포가 중단됐을 때 재시도 방법</summary>

| 마지막 상태 | 다음 조치 |
| --- | --- |
| `unconfirmed` · 명령 ID 있음 | `main`이 같은 커밋이면 다시 빌드합니다. `REDEPLOY_DEV`를 켜도 기존 명령의 결과만 조회합니다. |
| `unconfirmed` · 명령 ID가 `-` | 재실행을 멈추고 SSM 기록에서 대상 인스턴스·서비스·이미지 digest·제출 시각으로 원래 명령을 찾습니다. |
| `Failed` · `Cancelled` · `TimedOut` | 원인을 해결하고 같은 커밋을 다시 배포해야 할 때만 다음 빌드에서 `REDEPLOY_DEV`를 켭니다. |

</details>

슬롯 전환이 중단됐다면 기존 SSM 명령이 끝난 뒤 [수동 배포 작업](Jenkinsfile.dev)에서 중단된 `SERVICE`를 선택합니다. `REVISION`은 비우고 아래 옵션 중 하나만 켭니다.

- **도메인** · `RECOVER_DOMAIN`은 공개 검사 대기 중이면 새 슬롯을 다시 검사합니다. 전환 확정 중이면 확정을 마무리하고, 준비·복원 중이면 이전 슬롯으로 되돌립니다.
- **Gateway** · `RECHECK_GATEWAY`는 검증 대기 중인 슬롯을 확인하고 CORS와 Swagger 검사를 이어갑니다.

[Jenkins 메시지별 복구와 재시도](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/jenkins-deployment-recovery) · [배포 판정과 Sales API 검증 범위](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-rollback)

## 모니터링과 장애 대응

[Grafana 개발 서버 개요](https://cog-monitor.duckdns.org/d/erp-dev)에 개인 계정으로 로그인합니다. 포트 포워딩 없이 접속할 수 있고 기본 갱신 주기는 15초입니다.

1. **Gateway 지표 수집**이 정상인지 확인합니다. 수집이 끊기면 Redis 상태도 판단할 수 없습니다.
2. **Redis 차단 키 조회**와 **공개 도메인 · 서비스 상태**에서 장애 범위를 좁힙니다.
3. API 요청이 실패하면 응답 헤더의 `X-Request-Id`로 [Gateway 로그](https://cog-monitor.duckdns.org/d/erp-logs)를 검색합니다.

| 증상 | 먼저 확인할 곳 |
| --- | --- |
| 로그인 후 사용자 목록이 열리지 않습니다. | [업무 점검과 연속 실패 횟수](https://cog-monitor.duckdns.org/d/erp-api) |
| 배포 이후 응답이 느려졌습니다. | [API p95·p99](https://cog-monitor.duckdns.org/d/erp-api)와 [Jenkins 배포 시각](https://cog-monitor.duckdns.org/d/erp-cicd) |
| 서버 공간이나 메모리가 부족합니다. | [EC2 자원](https://cog-monitor.duckdns.org/d/erp-infra)과 [컨테이너별 사용량](https://cog-monitor.duckdns.org/d/erp-containers) |
| DB 지연이나 백업 실패가 의심됩니다. | [RDS 상태와 마지막 백업 검사](https://cog-monitor.duckdns.org/d/erp-db) |
| 알림이 도착하지 않습니다. | [Outbox 전송 상태](https://cog-monitor.duckdns.org/d/erp-outbox)와 [앱 전달 지연](https://cog-monitor.duckdns.org/d/erp-delivery) |

주문 승인 알림이 늦으면 판매 Outbox에서 **주문번호와 이벤트 유형**(`SO_APPROVED`)으로 검색합니다. `SENT`이면 이벤트 ID와 수신자 사번으로 알림함을 확인합니다. 발주 확정은 구매, 재고 부족은 재고의 [Outbox와 전송기](outbox/README.md)를 확인합니다. **미연결**은 발신 기록을 아직 읽을 수 없어 대기 건수를 알 수 없는 상태입니다.

Prometheus와 지표 수집 포트는 개발 EC2 내부에서만 접근할 수 있습니다. 서버 자체가 멈추면 외부의 AWS Lambda가 장애를 감지합니다. 장애·복구 알림은 한국어로 보내고, 비용 알림은 AWS Budgets에서 별도로 보냅니다.

[Grafana 장애 확인 순서](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/grafana-prometheus) · [백업과 복구](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/dev-operations) · [계정 권한과 경보 기준](monitoring/README.md)
