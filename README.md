# 현대파츠 ERP 인프라

현대파츠 ERP의 API Gateway, 개발 서버 구성, Jenkins 공통 파이프라인을 관리하는 저장소입니다.

[통합 Swagger](https://cog-erp.duckdns.org/swagger-ui/index.html) · [API 기본 주소](https://cog-erp.duckdns.org) · [Jenkins](https://cog-jenkins.duckdns.org/)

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

로그인 요청은 Gateway와 내부 Nginx를 거쳐 Auth로 갑니다. 로그인 후 부품 목록(`GET /api/v1/items`)을 열면 Gateway가 토큰을 검증하고 Item이 조회 권한을 확인한 뒤 부품 DB에서 목록을 읽습니다.

### 서비스 간 내부 호출

```mermaid
flowchart LR
    common["Auth · Inventory · Procurement · Sales"] -->|공통망| router["공용 내부 Nginx 한 개"]
    itemCallers["Sales · Procurement · Inventory"] -->|부품 조회망| router
    notifyCallers["Procurement · Inventory"] -->|발신자별 알림망| router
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
| Notification | `erp-notification:8086` | Procurement · Inventory |

부품을 내부에서 조회할 때는 검증된 사용자의 Bearer 토큰을 전달합니다. 알림 이벤트를 발신할 때는 호출 서비스의 이름이 `sub`에 담긴 발신용 토큰을 사용합니다. [서비스별 호출 경로와 권한](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-architecture)

Duck DNS의 A 레코드는 각 EC2의 고정 IP를 가리킵니다. 도메인 인증서는 각 서버의 기존 Certbot 타이머가 갱신합니다. Nginx 설정은 개발 EC2의 `/etc/nginx/conf.d/zz-cog-erp.conf`와 Jenkins EC2의 `/opt/erp-jenkins-edge/zz-cog-jenkins.conf`에 배치합니다. [도메인별 Nginx 설정](deploy/nginx)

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

## CI/CD

여섯 도메인 저장소는 Jenkins 공통 파이프라인을 사용합니다.

| 단계 | 작업 |
|---|---|
| CI | 임시 PostgreSQL 실행, Gradle 테스트 및 빌드 |
| 이미지 등록 | 빌드한 Docker 이미지를 Amazon ECR에 업로드 |
| CD | AWS Systems Manager를 통해 개발 EC2에 배포 |
| 배포 검증 | 후보 슬롯에서 기동과 API를 확인한 뒤 전환하고, 공개 HTTPS 경로에서 슬롯과 응답을 다시 확인 |
| 배포 확정 | 기존 Nginx 연결 처리가 끝나면 배포 이미지 digest를 기록하고 이전 슬롯을 중지. Gateway는 Jenkins에서 Swagger 실행까지 확인 |

슬롯 확인 GET은 HTTP 200과 대상 슬롯 헤더가 함께 와야 통과합니다. 502·503·504나 일시적인 연결 오류가 나면 1초 간격으로 최대 15회(첫 요청 포함) 확인합니다. 전환 직후 후보 슬롯이 끝까지 검사를 통과하지 못하면 이전 슬롯으로 되돌리고 공개 경로를 다시 확인합니다.

`main` 빌드가 성공하고 배포 대상이 설정되어 있으면 해당 서비스의 후보 슬롯으로 자동 배포합니다. 특정 버전을 검증할 때는 Jenkins의 `erp-dev-release`에서 해당 서비스의 `develop`에 병합된 커밋을 지정할 수 있습니다. 개발 서버에서는 한 번에 한 서비스만 전환합니다. 도메인 배포가 중단되면 `erp-dev-release`에서 중단된 `SERVICE`를 선택하고 `RECOVER_DOMAIN`을 켠 뒤 `REVISION`을 비워 실행합니다. 전환을 확정하던 중이었다면 확정을 마무리하고, 준비 또는 복원 중이었다면 이전 슬롯으로 복원합니다. 다른 서비스가 전환 중이면 복구를 거부합니다. 배포 중단 시 재개 방법과 Sales 업무 API 검증 범위는 [배포 판정과 복구 Wiki](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-rollback)에서 확인할 수 있습니다.

도메인 `main` 자동 배포는 SSM 명령을 제출할 때 빌드 번호, 명령 ID, 이미지 digest를 커밋별로 기록합니다. 상태 조회가 끊기거나 대기가 끝나면 이력은 `unconfirmed`로 남습니다. 같은 커밋을 다시 빌드하면 기존 명령의 결과부터 조회하며, `REDEPLOY_DEV`를 켜도 이 단계에서는 새 명령을 보내지 않습니다. 기존 명령이 실패로 확정된 후 새 배포가 필요하면 다음 빌드에서 `REDEPLOY_DEV`를 선택합니다. 제출 응답 자체를 잃어 ID가 `-`이면 자동 재전송은 중지됩니다. 이때는 SSM 실행 기록에서 대상 인스턴스·서비스·digest·제출 시각을 대조해 원래 명령을 확인해야 합니다.

슬롯 전환 직후 공개 경로에서 502·503·504가 발생하면 최초 호출을 포함해 최대 15회 확인합니다. 새 슬롯 검증이 계속 실패하면 이전 슬롯으로 복원하고 다시 검사합니다. [Jenkins 메시지별 복구와 재시도](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/jenkins-deployment-recovery)

- [Jenkins 공통 파이프라인](vars/erpService.groovy)
- [SSM 배포 요청](resources/erp/deploy-dev.sh)
- [EC2 배포 스크립트](deploy/deploy-service.sh)
