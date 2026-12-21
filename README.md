# 현대파츠 ERP 인프라

현대파츠 ERP의 API Gateway, 개발 서버 구성, Jenkins 공통 파이프라인을 관리하는 저장소입니다.

[통합 Swagger](https://cog-erp.duckdns.org/swagger-ui/index.html) · [API 기본 주소](https://cog-erp.duckdns.org) · [Jenkins](https://cog-jenkins.duckdns.org/) · [Grafana](https://cog-monitor.duckdns.org/d/erp-dev)

## 개발 환경 아키텍처

개발 EC2(`m7i-flex.large`, 8 GiB)에서 Gateway와 여섯 업무 서비스는 각각 Blue·Green 슬롯을 사용합니다. 배포 중에는 Nginx가 새 요청을 어느 슬롯으로 보낼지 전환합니다. 각 서비스는 공용 RDS 인스턴스 안의 자기 데이터베이스를 사용합니다.

### 브라우저에서 업무 API를 호출할 때

```mermaid
flowchart TD
    client["ERP 프론트 · Swagger UI"] -->|HTTPS| host
    subgraph ec2["개발 EC2"]
        host["호스트 Nginx"] --> gw["활성 Gateway"]
        gw -->|API 경로별 전달| router["공용 내부 Nginx · domain-router"]
        router --> auth["Auth · 인증"]
        auth -->|토큰과 차단 키 관리| redis[("Redis · redis:6379")]
        gw -->|차단 키 존재 여부 확인| redis
        router --> item["Item · 부품"]
        router --> inv["Inventory · 재고"]
        router --> proc["Procurement · 구매"]
        router --> sales["Sales · 판매"]
        router --> notif["Notification · 알림"]
    end
    auth & item & inv & proc & sales & notif --> db[("RDS PostgreSQL · 서비스별 DB 6개")]
```

로그인 요청은 Gateway와 내부 Nginx를 거쳐 Auth로 갑니다. 로그인 후 부품 목록(`GET /api/items`)을 열면 Gateway가 토큰을 검증하고 Item이 조회 권한을 확인한 뒤 부품 DB에서 목록을 읽습니다.

통합 Swagger에서는 아래 공개 주소로 요청합니다. Gateway가 인증 후 각 서비스의 기존 주소로 전달하므로 기존 클라이언트는 계속 `/api/v1/...`을 사용할 수 있습니다. 등록 응답의 `Location`도 요청한 주소 형식을 따릅니다.

| 기능 | 통합 Swagger | 기존 클라이언트와 내부 서비스 |
| --- | --- | --- |
| 구매 공급사 | `/api/vendors` | `/api/v1/vendors` |
| 구매 발주 | `/api/purchase-orders` | `/api/v1/purchase-orders` |
| 판매 주문 | `/api/sales-orders` | `/api/v1/sales-orders` |
| 부품 | `/api/items` | `/api/v1/items` |
| 알림 | `/api/notifications` | `/api/v1/notifications` |

내부 알림 발송 경로는 Gateway에 공개하지 않습니다.

### 서비스 간 내부 호출

```mermaid
flowchart LR
    common["Auth · Inventory · Procurement · Sales"] -->|공통망| router["공용 내부 Nginx 한 개"]
    itemCallers["Sales · Procurement · Inventory"] -->|부품 조회망| router
    outbox["Sales · Procurement · Inventory 각 DB의 Outbox"] --> notifyCallers["서비스별 전송기"]
    notifyCallers -->|발신자별 알림망| router
    router -->|공통망으로 들어온 요청| commonTargets["Auth · Inventory · Procurement · Sales 활성 슬롯"]
    router -->|부품 조회망으로 들어온 요청| item["Item 활성 슬롯"]
    router -->|알림망으로 들어온 요청| notify["Notification 활성 슬롯"]
```

예를 들어 Sales는 `http://erp-item:8082`로 부품을 조회합니다. 요청은 부품 조회망의 내부 Nginx를 거쳐 Item의 활성 슬롯에 도달하므로 배포 중에도 호출 주소는 같습니다. 아래 표는 Compose에서 연결할 수 있는 범위입니다. 실제 업무 연동에는 대상 API의 배포와 권한 확인이 필요합니다.

| 호출 대상 | 내부 주소 | 호출 가능한 다른 업무 서비스 |
| --- | --- | --- |
| Auth | `erp-auth:8081` | Inventory · Procurement · Sales |
| Item | `erp-item:8082` | Sales · Procurement · Inventory |
| Inventory | `erp-inventory:8083` | Auth · Procurement · Sales |
| Procurement | `erp-procurement:8084` | Auth · Inventory · Sales |
| Sales | `erp-sales:8085` | Auth · Inventory · Procurement |
| Notification | `erp-notification:8086` | Sales · Procurement · Inventory |

부품을 내부에서 조회할 때는 검증된 사용자의 Bearer 토큰을 전달합니다. 알림 이벤트를 발신할 때는 호출 서비스의 이름이 `sub`에 담긴 발신용 토큰을 사용합니다. [서비스별 호출 경로와 권한](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-architecture)

### 외부 접속 주소

개발 EC2의 Nginx가 호스트 이름에 따라 요청을 API Gateway 또는 Grafana로 전달합니다. Jenkins는 별도 EC2에서 실행됩니다. DuckDNS에서 각 도메인은 해당 EC2의 고정 IP를 가리키며, 각 서버의 Certbot 타이머가 HTTPS 인증서를 갱신합니다.

| 용도 | 도메인 | 서버의 Nginx 설정 |
| --- | --- | --- |
| ERP API · Swagger | [cog-erp.duckdns.org](https://cog-erp.duckdns.org/swagger-ui/index.html) | [`/etc/nginx/conf.d/zz-cog-erp.conf`](deploy/nginx/cog-erp.conf) |
| Grafana | [cog-monitor.duckdns.org](https://cog-monitor.duckdns.org/d/erp-dev) | [`/etc/nginx/conf.d/zz-cog-monitor.conf`](monitoring/setup-https.sh) |
| Jenkins | [cog-jenkins.duckdns.org](https://cog-jenkins.duckdns.org/) | [`/opt/erp-jenkins-edge/zz-cog-jenkins.conf`](deploy/nginx/cog-jenkins.conf) |

- [Gateway 라우팅 설정](api-gateway/src/main/resources/application.yml)
- [서비스별 네트워크 설정](compose.blue-green.yaml)

### 계정 정지와 Redis

Auth는 계정을 정지할 때 `refresh:{사용자 ID}`에 저장한 리프레시 토큰 해시를 지우고 `blocked:{사번}` 키를 액세스 토큰 유효 시간(기본 10분)만큼 유지합니다. 정지를 해제하면 차단 키만 삭제합니다.

Gateway는 보호 경로에서 JWT를 검증한 뒤 사번으로 차단 키가 있는지 확인합니다. 차단되면 `403 ACCOUNT_SUSPENDED`, Redis 연결 실패나 조회 시간 초과 시에는 `503 AUTH_UNAVAILABLE`을 반환합니다. 로그인과 재발급 POST 요청, 헬스체크는 이 검사를 거치지 않습니다.

개발 서버에서는 Auth와 Gateway의 두 슬롯이 같은 Redis를 사용합니다. Gateway 전용 계정은 `blocked:*`에 대한 `EXISTS`만 허용합니다. [개발 서버의 네트워크와 권한 설정](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/gateway-redis-acl)

### 로컬에서 Auth와 Gateway 연결하기

1. Auth와 Gateway를 실행할 두 터미널에 같은 로컬용 `JWT_SECRET`을 설정합니다.
2. `erp-auth`에서 `docker compose up -d`로 DB와 Redis를 띄운 뒤 `./gradlew bootRun`으로 Auth를 시작합니다.
3. `infra`에서 `docker compose up -d --build gateway`를 실행합니다. Gateway는 Auth의 Docker 네트워크에서 `redis:6379`로 연결하고, 호스트의 Auth는 기본값 `localhost:16379`를 사용합니다.
4. `http://localhost:8080/health/auth`가 UP인지 확인하고 로그인한 뒤, 발급받은 토큰으로 보호 API를 호출해 Redis 연결도 확인합니다. 종료할 때는 `infra`에서 Gateway 컨테이너를 먼저 제거하고(`docker compose rm -sf gateway`), `erp-auth`에서 `docker compose down`을 실행합니다.

기본 네트워크는 `erp-auth_default`입니다. Auth를 `docker compose -p my-auth up -d`로 실행했다면 Gateway를 시작할 때 `AUTH_REDIS_NETWORK=my-auth_default`를 설정합니다. Auth의 Redis 호스트 포트를 변경한 경우 호스트에서 실행하는 Auth의 `SPRING_DATA_REDIS_PORT`도 그 포트로 맞춥니다.

## 개발 서버 모니터링

[현대파츠 ERP · 개발 서버](https://cog-monitor.duckdns.org/d/erp-dev)를 열고 개인 Grafana 계정으로 로그인합니다. 포트 포워딩은 필요 없습니다. 대시보드는 기본 15초 간격으로 갱신됩니다.

1. **Gateway 지표 수집**이 정상인지 먼저 확인합니다. 수집이 끊기면 Redis 상태도 판단할 수 없습니다.
2. **Redis 차단 키 조회**와 **공개 도메인 · 서비스 상태**에서 문제가 있는 구간을 찾습니다.
3. Gateway를 거친 `/api/` 요청이 실패하면 응답 헤더의 `X-Request-Id`로 Gateway 로그를 검색합니다.

| 확인할 질문 | 대시보드 |
| --- | --- |
| 로그인은 되는데 사용자 목록이 열리지 않나요? | [최근 업무 점검과 연속 실패 횟수](https://cog-monitor.duckdns.org/d/erp-api) |
| 백업이 실제로 진행됐나요? | [자동 백업 판정과 마지막 검사 시각](https://cog-monitor.duckdns.org/d/erp-db) |
| 배포 이후 느려진 요청은 무엇인가요? | [API의 p95·p99](https://cog-monitor.duckdns.org/d/erp-api) · [Jenkins 빌드와 배포 시각](https://cog-monitor.duckdns.org/d/erp-cicd) |
| 서버 공간과 메모리가 충분한가요? | [EC2 자원](https://cog-monitor.duckdns.org/d/erp-infra) · [컨테이너별 사용량](https://cog-monitor.duckdns.org/d/erp-containers) |
| DB가 느렸는지, 어떤 요청이 실패했는지 어떻게 찾나요? | [RDS 상태](https://cog-monitor.duckdns.org/d/erp-db) · [요청 ID로 로그 찾기](https://cog-monitor.duckdns.org/d/erp-logs) |

알림이 늦으면 [Outbox와 인앱 전달 현황](https://cog-monitor.duckdns.org/d/erp-outbox)에서 주문 승인은 판매, 발주 확정은 구매, 재고 부족은 재고의 [Outbox와 전송기](outbox/README.md)를 먼저 확인합니다. 전송이 끝났다면 알림 서비스의 전달 내역을 확인합니다. **미연결**은 발신 기록을 아직 읽을 수 없다는 뜻입니다. 이 상태에서는 대기 건수를 알 수 없습니다.

개발 서버가 멈추면 AWS Lambda가 외부에서 장애를 감지합니다. 장애와 복구 알림은 한국어로 전송합니다. 비용 알림은 AWS Budgets에서 별도로 보냅니다. Prometheus와 수집용 포트는 개발 EC2 내부에서만 접근할 수 있습니다. [계정 권한, 경보 기준과 운영자 점검 절차](monitoring/README.md)를 참고하세요.

## CI/CD

### 개발 서버 배포

**자동 배포** · 도메인 서비스는 `DEV_INSTANCE_ID`가 설정돼 있으면 `main` 빌드 성공 후 개발 서버에 배포된다.

**수동 배포** · [Jenkins → erp-dev-release](https://cog-jenkins.duckdns.org/job/erp-dev-release/)에서 서비스와 커밋을 지정한다.

| 대상 | `SERVICE` | `REVISION` (40자리 SHA) |
| --- | --- | --- |
| 도메인 | 해당 서비스명 | 해당 저장소의 `develop`에 포함된 커밋 |
| Gateway | `api-gateway` | `infra`의 `main` 또는 `develop`에 포함된 커밋 |

### 슬롯 전환과 검증

여섯 도메인은 임시 PostgreSQL을 띄워 Gradle 테스트와 빌드를 진행한다. Jenkins는 이미지를 Amazon ECR에 올리고 SSM으로 개발 EC2에 배포를 요청한다.

1. **전환 전** — 후보 슬롯의 기동 상태와 API를 확인한 뒤 Nginx가 새 요청을 후보 슬롯으로 보낸다.
2. **전환 직후** — 공개 HTTPS 경로에서 슬롯과 API 응답을 확인한다. 검증에 실패하면 이전 슬롯으로 되돌리고 다시 확인한다.
3. **배포 확정** — Gateway는 Jenkins에서 [CORS 사전 요청](ci/check-cors.cjs)과 [Swagger 실행](ci/check-swagger.cjs)이 모두 통과해야 확정한다. 기존 Nginx 연결 처리가 끝나면 이미지 digest를 기록하고 이전 슬롯을 중지한다.

> **슬롯 확인 GET**은 HTTP 200과 대상 슬롯 헤더가 함께 와야 통과한다.
> 슬롯 헤더가 맞지 않거나 502·503·504 또는 일시적인 연결 오류가 발생하면 1초 간격으로 최대 15회 확인한다(첫 요청 포함).

### Gateway 배포 시 로그인 CORS 확인

Jenkins가 공개 Swagger와 같은 슬롯에 `OPTIONS /api/auth/login`을 보낸다. 실제 로그인에 필요한 `POST`와 `Content-Type`을 허용하는지 확인한다. 이 검사에는 계정 정보나 쿠키를 보내지 않는다.

| 요청 출처 | 통과 조건 |
| --- | --- |
| [프론트](https://erp-frontend-pi-gray.vercel.app) · [develop 미리보기](https://erp-frontend-git-develop-heui-jeong-wu.vercel.app) | 각각 2xx, 요청한 출처와 동일한 허용 주소, 인증 정보 허용, `POST`와 `Content-Type` 허용 |
| 미등록 주소 `https://erp-cors-denied.vercel.app` | 403, `Access-Control-Allow-*` 헤더 없음 |

- 세 응답이 같은 슬롯에서 왔는데 허용·차단 조건을 어기면 이전 슬롯으로 복원하고 두 검사를 다시 실행한다.
- 일시적인 연결 오류나 502·503·504가 발생하면 해당 요청만 0.5초, 1초 뒤에 다시 보낸다. 시도당 제한은 8초다. 응답을 확인할 수 없거나 슬롯이 다르면 배포 확정을 보류한다.
- Jenkins **Console Output**에서 `CORS`로 시작하는 줄을 찾는다. 시작 시각(UTC), 시도 번호, 연결 단계, 소요 시간(ms), 상태 코드와 슬롯, 요청 ID로 실패 지점을 확인한다. 응답이 없으면 네트워크 오류 코드가 남는다.

### 도메인 자동 배포가 멈췄을 때

Jenkins가 대기를 끝내도 EC2에서는 배포가 진행 중일 수 있다. **Console Output**에서 기존 SSM 명령의 결과부터 확인한다.

| 상태 | 다음 조치 |
| --- | --- |
| `unconfirmed` · 명령 ID 있음 | `main`이 같은 커밋이면 다시 빌드한다. `REDEPLOY_DEV`를 켜도 기존 명령의 결과만 조회한다. |
| `unconfirmed` · 명령 ID가 `-` | 재실행을 멈춘다. SSM 기록에서 인스턴스·서비스·이미지 digest·제출 시각으로 원래 명령을 찾는다. |
| `Failed` · `Cancelled` · `TimedOut` | 실패 원인을 해결한 뒤 같은 커밋을 다시 배포할 때만 다음 빌드에서 `REDEPLOY_DEV`를 켠다. |

### 중단된 슬롯 전환 복구

SSM 명령이 끝난 뒤 `erp-dev-release`에서 중단된 서비스(`SERVICE`)를 선택한다. `REVISION`은 비우고 아래 옵션 중 하나만 켠다.

- **도메인** · `RECOVER_DOMAIN` — 확정 중이면 마무리하고, 준비·복원 중이면 이전 슬롯으로 되돌린다.
- **Gateway** · `RECHECK_GATEWAY` — 검증 대기 중인 슬롯을 다시 확인하고 CORS와 Swagger 검증을 이어간다.

개발 서버는 한 번에 한 서비스만 전환한다. 다른 서비스가 전환 중이면 그 배포부터 확인한다.

---

**Wiki** · [Jenkins 메시지별 복구와 재시도](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/jenkins-deployment-recovery) · [배포 판정과 Sales API 검증 범위](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-rollback)

**코드** · [공통 파이프라인](vars/erpService.groovy) · [수동 배포](Jenkinsfile.dev) · [SSM 배포 요청](resources/erp/deploy-dev.sh) · [EC2 배포](deploy/deploy-service.sh)
