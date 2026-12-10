# 현대파츠 ERP 인프라

현대파츠 ERP의 API Gateway, 개발 서버 구성, Jenkins 공통 파이프라인을 관리하는 저장소입니다.

각 도메인은 독립된 저장소에서 개발하며, 개발 서버에서는 하나의 HTTPS 주소로 전체 API에 접근할 수 있도록 구성했습니다.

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

- [개발 서버 통합 Swagger](https://3.35.239.80/swagger-ui/index.html)
- [Gateway 라우팅 설정](api-gateway/src/main/resources/application.yml)
- [서비스별 네트워크 설정](compose.blue-green.yaml)

## CI/CD

여섯 도메인 저장소는 Jenkins 공통 파이프라인을 사용합니다.

| 단계 | 작업 |
|---|---|
| CI | 임시 PostgreSQL 실행, Gradle 테스트 및 빌드 |
| 이미지 등록 | 빌드한 Docker 이미지를 Amazon ECR에 업로드 |
| CD | AWS Systems Manager를 통해 개발 EC2에 배포 |
| 배포 검증 | 후보 슬롯에서 기동과 API를 확인한 뒤 전환하고, 공개 HTTPS 경로에서 슬롯과 응답을 다시 확인 |
| 배포 확정 | 기존 Nginx 연결 처리가 끝나면 배포 이미지 digest를 기록하고 이전 슬롯을 중지. Gateway는 Jenkins에서 Swagger 실행까지 확인 |

`main` 빌드가 성공하고 배포 대상이 설정되어 있으면 해당 서비스의 후보 슬롯으로 자동 배포합니다. 개발 서버에서는 한 번에 한 서비스만 전환합니다. 배포 중단 시 재개 방법과 Sales 업무 API 검증 범위는 [배포 판정과 복구 Wiki](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-rollback)에서 확인할 수 있습니다.

- [Jenkins 공통 파이프라인](vars/erpService.groovy)
- [SSM 배포 요청](resources/erp/deploy-dev.sh)
- [EC2 배포 스크립트](deploy/deploy-service.sh)

### 개발 서버 수동 배포

Jenkins의 `erp-dev-release`에서 배포할 서비스와 전체 커밋 SHA를 지정합니다.

- 도메인: `develop`에 머지된 커밋
- Gateway: infra 저장소의 `main` 또는 `develop`에 포함된 커밋

같은 커밋은 자동으로 다시 배포하지 않습니다. 배포 실패 원인을 해결한 뒤 같은 커밋을 다시 올리려면 해당 서비스의 `main` Job에서 `REDEPLOY_DEV`를 선택하세요.

### SQL 변경 검증

`erp-sql-restart`는 Jenkins가 실행 중일 때 10분마다 여섯 도메인의 팀 브랜치 PR을 확인합니다.

앱 리소스의 SQL이 변경된 경우 임시 PostgreSQL에서 앱을 두 번 기동해 기존 업무 데이터와 시드 데이터가 유지되는지 검사합니다.

검사 결과는 GitHub PR에서 확인할 수 있으며, `Details`를 누르면 Jenkins 빌드 로그로 이동합니다.

Jenkins EC2가 중지된 동안에는 검사를 실행하지 않습니다. 서버를 다시 기동하면 다음 스캔에서 중단된 검사를 처음부터 실행합니다.

## 로컬 개발

로컬에서는 Docker Compose로 Gateway와 PostgreSQL을 실행하고, 담당 도메인 앱은 각 저장소에서 실행합니다.

통합 API 요청은 `localhost:8080`으로 보내면 됩니다.

- [로컬 Compose](compose.yaml)
- [팀원별 실행 방법 및 인프라 운영 가이드](https://app.notion.com/p/4246da9ae26a8155865dc26bada91738)

## 개발 서버 운영

Gateway와 Auth는 같은 환경의 `JWT_SECRET`을 사용합니다. 알림 발신을 허용할 서비스는 `NOTIFICATION_PUBLISHERS`에 등록합니다.

| 상황 | 확인할 곳 |
| --- | --- |
| 빌드 실패 | GitHub 커밋 검사의 `Details`에서 Jenkins 빌드를 열고 `Console Output`의 첫 오류를 확인합니다. |
| 배포 도중 중단 | Gateway는 `erp-dev-release`에서 `RECHECK_GATEWAY`를 선택합니다. 업무 서비스 복구는 [배포 판정과 복구](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-rollback)를 따릅니다. |
| DB 스키마 변경 | 슬롯 전환 중에는 두 버전이 같은 DB를 사용합니다. 기존 버전에서도 주문 등록 등 쓰기 작업이 가능한지 확인합니다. |
| 서버 자원 확인 | [리소스 점검 스크립트](deploy/observe-dev.sh)로 가용 메모리, 스왑, 컨테이너 사용량을 확인합니다. |

서버를 새로 구성할 때는 [개발 Compose](compose.dev.yaml), [블루·그린 이관 스크립트](deploy/enable-dev-blue-green.sh), [EC2 운영 기록](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/reference-notes)을 참고하세요.
