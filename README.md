# 현대파츠 ERP 인프라

현대파츠 ERP의 API Gateway, 개발 서버 구성, Jenkins 공통 파이프라인을 관리하는 저장소입니다.

각 도메인은 독립된 저장소에서 개발하며, 개발 서버에서는 하나의 HTTPS 주소로 전체 API에 접근할 수 있도록 구성했습니다.

## 개발 환경 아키텍처

```mermaid
flowchart LR
    Client["ERP 프론트 · Swagger UI"] -->|HTTPS| Nginx
    subgraph EC2["개발 EC2 · erp-dev"]
        Nginx["호스트 Nginx"] --> Gateway["Gateway 활성 슬롯"]
        Gateway --> Router["공용 내부 Nginx · domain-router"]
        Router --> Services["서비스별 활성 슬롯<br/>인증 · 부품 · 재고 · 구매 · 판매 · 알림"]
    end
    Services -->|서비스별 DB 계정| DB[("Amazon RDS for PostgreSQL<br/>인스턴스 1개 · 데이터베이스 6개")]
```

개발 EC2는 `m7i-flex.large`(8 GiB)를 사용합니다. 호스트 Nginx가 HTTPS 요청을 받고, Gateway가 CORS와 경로별 라우팅을 처리합니다. 내부 Nginx 한 개가 여섯 도메인의 고정 주소를 각각의 활성 슬롯에 연결합니다.

브라우저에서 부품을 조회하면 Gateway가 토큰을 검증한 뒤 내부 Nginx를 통해 Item으로 전달합니다. Sales가 같은 부품을 조회할 때는 내부 주소 `http://erp-item:8082`로 요청합니다. 두 경로 모두 내부 Nginx에서 Item의 활성 슬롯으로 이어지므로 배포 때 호출 주소를 바꿀 필요가 없습니다.

### 서비스 간 내부 호출

다음은 개발 Compose에서 다른 업무 서비스의 고정 주소로 연결할 수 있는 범위입니다. 실제 업무 호출에는 대상 API의 배포와 권한 검사가 필요합니다.

| 호출 대상 | 내부 주소 | 호출 가능한 다른 업무 서비스 |
| --- | --- | --- |
| Auth | `erp-auth:8081` | Inventory · Procurement · Sales |
| Item | `erp-item:8082` | Sales · Procurement · Inventory |
| Inventory | `erp-inventory:8083` | Auth · Procurement · Sales |
| Procurement | `erp-procurement:8084` | Auth · Inventory · Sales |
| Sales | `erp-sales:8085` | Auth · Inventory · Procurement |
| Notification | `erp-notification:8086` | Procurement · Inventory |

Auth·Inventory·Procurement·Sales는 공통망을 사용합니다. Item은 부품 조회 전용망을, Notification은 발신 서비스별 전용망을 사용합니다. 외부 요청을 중계하는 Gateway는 여섯 서비스 모두에 연결됩니다. [서비스 흐름도 Wiki](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-architecture) · [블루·그린 네트워크 설정](compose.blue-green.yaml)

- [Gateway 라우팅 설정](api-gateway/src/main/resources/application.yml)
- [개발 서버 Compose](compose.dev.yaml)
- [통합 Swagger UI](https://3.35.239.80/swagger-ui/index.html)

Swagger UI에서 도메인을 선택해 API 명세를 확인하고 직접 호출할 수 있습니다. 로컬 Gateway에서도 동일한 경로를 사용합니다.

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

빌드에 실패하면 배포하지 않습니다. 배포 이력에서 서비스, 커밋 SHA, ECR 이미지 digest를 확인할 수 있습니다.

[Jenkinsfile.dev](Jenkinsfile.dev)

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

### 최초 설정

[최초 이관 절차](#개발-서버-블루그린-배포)에 따라 개발 EC2의 `/opt/erp`에 Compose 파일과 배포 스크립트를 설치하고 기존 환경 파일, 검증 계정, ECR 이미지를 확인합니다.

SSM 문서 `ERP-DeployServiceDev`의 기본 버전은 [서비스 허용 목록](deploy/ssm-dev.json)과 맞춰야 합니다. Jenkins Job은 infra 저장소 `main`의 `Jenkinsfile.dev`를 사용하도록 설정합니다.

### 환경 변수 및 검증 계정

Gateway와 Auth는 같은 환경의 `JWT_SECRET`을 사용합니다.

개발 서버에서는 `/opt/erp/.env`에 키를 설정하고, 재배포하더라도 기존 값을 유지합니다. 로컬에서도 Gateway와 Auth에 동일한 키를 전달해야 합니다.

배포 검증에 사용하는 계정은 다음과 같습니다.

| 구분 | 설정 위치 |
|---|---|
| Auth 로그인 | `/opt/erp/smoke-headers/auth-login.json` |
| 구매 서비스 검증 | `/opt/erp/smoke-headers/procurement-login.json` |
| Jenkins Swagger 검증 | Jenkins Credentials `erp-swagger-hq-staff` |

EC2의 검증 계정 파일에는 `employeeNumber`와 `password`를 지정하고, root 전용 권한(`0600`)으로 관리합니다.

구매 서비스와 Jenkins Swagger 검증에는 `HQ_STAFF` 역할의 계정을 사용합니다.

Auth 배포 시에는 검증 계정 파일과 필수 필드를 먼저 확인한 뒤 후보 슬롯을 검증합니다.

알림 이벤트 연동에 필요한 `NOTIFICATION_PUBLISHERS`는 발행을 허용할 서비스의 토큰 주체를 쉼표로 구분해 지정합니다.

### 리소스 확인

팀 연동이나 배포 중 서버 상태를 확인할 때는 [observe-dev.sh](deploy/observe-dev.sh)를 사용합니다.

- 가용 메모리 및 스왑 사용량
- 컨테이너별 리소스 사용량
- 공급사 API 응답 시간

컨테이너 교체 시에도 같은 항목이 Jenkins 콘솔에 기록됩니다.

컨테이너 로그는 다음 배포부터 파일당 10MB, 최대 3개로 관리합니다.

### Docker 이미지 관리

배포에 성공한 이미지는 서비스별로 다음 태그에 보관합니다.

| 태그 | 용도 |
|---|---|
| `erp-rollback/<서비스>:accepted` | 마지막으로 검증을 통과한 이미지 |
| `erp-rollback/<서비스>:previous` | 이전 정상 이미지 |

Gateway는 Swagger 검증까지 통과해야 보관 태그를 갱신합니다.

오래된 이미지의 정리 후보는 EC2의 `/opt/erp`에서 확인할 수 있습니다.

```sh
. ./registry.env
./list-old-images.py "$DEV_ECR_REGISTRY"
```

두 보관 태그가 모두 존재하는 서비스 중 생성 후 7일이 지난 이미지만 정리 후보에 포함합니다. 실행 중인 컨테이너와 배포·복구 기록에서 참조하는 이미지는 제외합니다.

## 장애 대응

### Gateway 배포 중 Jenkins가 중지된 경우

Swagger 검증 중 Jenkins가 중지되면 `erp-dev-release`에서 다음 옵션으로 실행합니다.

- 서비스: `api-gateway`
- 작업: `RECHECK_GATEWAY`

커밋 SHA는 다시 입력하지 않아도 됩니다.

새 컨테이너가 실행 중이면 API와 Swagger 검증을 이어서 진행합니다. 컨테이너 교체 전에 중단됐거나 복구 중이었다면 배포 시작 시 기록한 마지막 정상 이미지로 복원합니다.

복구는 헬스체크와 공급사 목록 조회가 모두 성공해야 완료됩니다.

### GitHub 브랜치별 Jenkins 결과

백엔드 6개 저장소의 GitHub 커밋 검사에서 `jenkins/develop`은 develop 빌드, `jenkins/main`은 main 빌드 결과를 표시합니다. 두 브랜치가 같은 커밋을 가리키면 GitHub는 두 결과를 함께 표시합니다. 각 검사의 Details에서 해당 브랜치의 Jenkins 빌드를 열 수 있습니다.

컨트롤러에 백엔드 멀티브랜치 Job을 새로 만들면 `github-scm-trait-notification-context` 플러그인을 설치하고 [브랜치 상태 설정 스크립트](jenkins/admin/configure-branch-status.groovy)를 Script Console에서 실행합니다. 설정은 각 Job에 저장됩니다.

### Jenkins 빌드 실패

도메인 및 infra의 `main`, `develop` 빌드와 개발 배포, SQL 재기동 검사에서 오류가 발생하면 빌드 설명에 실패 원인을 표시합니다.

분류되지 않은 오류는 해당 빌드의 `Console Output`에서 확인합니다.

Jenkinsfile 컴파일 오류는 파이프라인 실행 전에 발생하므로 컨트롤러의 완료 이벤트에서 별도로 처리합니다.

Jenkins 컨트롤러를 재구축할 때는 다음 파일을 `JENKINS_HOME/init.groovy.d/`에 설치해야 합니다.

```text
jenkins/init.groovy.d/erp-failure-summary.groovy
```

infra 빌드에서는 Gateway 이미지를 생성하기 전에 공통 파이프라인, 개발 배포, SQL 재기동 파이프라인을 현재 Jenkins의 Declarative 검사기로 확인합니다.

### 개발 서버 재배포

백엔드 `main` Job은 개발 서버와 서비스별로 커밋 SHA, 빌드 번호, 배포 결과를
Jenkins 빌드 에이전트의 영속 볼륨 `/home/jenkins/agent/dev-deploy-history/<개발 인스턴스 ID>/<서비스>/`에 기록한다.
같은 커밋은 테스트 후 이미지 빌드와 서버 교체를 건너뛴다. 직전 시도가 실패했거나
중단됐으면 빌드도 실패로 표시한다. 원인을 해결한 뒤 같은 커밋을 다시 배포하려면
해당 서비스의 main Job에서 `REDEPLOY_DEV`를 선택한다.
에이전트를 교체할 때는 이 기록도 복원한다. 같은 환경을 배포하는 에이전트는 같은 기록을 사용해야 한다.

### 부품·알림 인증과 권한

외부 클라이언트는 Gateway로 접속한다. Gateway는 ACCESS 토큰의 서명과 만료를 확인하고 업무 권한은 각 서비스가 검사한다. 기본 Compose는 도메인 포트를 호스트 루프백에 게시한다. 블루·그린 구성에서는 호스트 Nginx가 Gateway의 루프백 포트에 연결하고, 업무 서비스는 내부 네트워크에서 통신한다.

Item #22·Notification #16 적용 후 내부 백엔드는 원본 Bearer 토큰으로 Compose 서비스 주소를 직접 호출할 수 있다. Item의 기본 허용 호출자는 판매·구매·재고, Notification은 구매·재고다. 각 서비스에서 `TRUSTED_SERVICE_PEERS`로 신뢰하는 호출자를 지정한다. 이 목록에 넣은 서비스는 외부에서 받은 미검증 토큰을 그대로 전달하지 않아야 한다.

- 부품 조회 예시: `GET http://erp-item:8082/api/v1/items?skus=A,B`
- 내부 알림 발신: `POST http://erp-notification:8086/internal/notifications/events`. 직접 발신 시 서비스 토큰의 사번(sub)은 호출 서비스의 등록 이름과 일치해야 하고, 발신 역할과 허용 목록도 확인한다. 내부 Gateway 경로도 지원하며 개발 HTTPS 프록시는 이벤트 경로를 공개하지 않는다.

구버전 JWT 검증 이미지를 롤백으로 사용하는 동안에는 해당 서비스의 기존 환경 설정을 유지한다.

### 개발 서버 블루·그린 배포

Gateway와 여섯 업무 서비스(Auth, Item, Inventory, Procurement, Sales, Notification)는 각각 Blue와 Green 슬롯을 가진다. 평소에는 서비스별로 슬롯 하나만 실행한다. 배포할 때 해당 서비스의 새 슬롯을 시작하고 검증한 뒤 이전 슬롯을 중지한다. 전체 개발 서버는 기존 EIP와 HTTPS 주소를 사용한다.

| 경로 | 요청을 전달하는 곳 |
| --- | --- |
| 외부 → Gateway | 호스트 Nginx가 활성 슬롯의 루프백 포트(8080 또는 18080)로 전달한다. 두 슬롯은 `gateway`의 네트워크를 공유한다. |
| Gateway 및 내부 서비스 → 업무 서비스 | 내부 Nginx 한 개(`domain-router`)가 기존 `erp-서비스:포트` 주소를 활성 슬롯으로 연결한다. |
| 부품 내부 조회 | Item의 전용 진입 네트워크에는 Gateway, Sales, Procurement, Inventory만 연결한다. |
| 알림 내부 발신 | Gateway, Procurement, Inventory는 각각 전용 네트워크로 접속한다. Nginx가 요청을 같은 발신자에 대응하는 백엔드 네트워크로 전달해 Notification이 실제 발신 서비스와 토큰의 사번을 대조할 수 있다. |

**최초 이관**

기존 단일 컨테이너 구성에서 처음 전환할 때는 일시적으로 서비스가 중단된다. 팀과 점검 시간을 정하고, 운영 중인 서비스의 이미지가 `deployed.env`에 digest로 고정되어 있는지 확인한다. 배포 중인 두 버전이 같은 DB 스키마를 사용하므로 DB 변경은 양쪽과 호환되어야 한다. RDS의 연결 한도에는 배포 대상 앱의 커넥션 풀 하나가 추가될 여유가 필요하다.

1. 검증한 infra main 커밋의 `compose.dev.yaml`, `compose.blue-green.yaml`과 `deploy/`의 `enable-dev-blue-green.sh`, `blue-green.py`, `deploy-service.sh`, `check-dev-api.sh`, `observe-dev.sh`를 개발 서버 `/opt/erp`에 설치한다. Compose 2.24.4 이상, 기존 환경 파일, ECR 이미지, TLS 설정과 스모크 계정을 사용한다.
2. 개발 서버의 `/opt/erp`에서 `sudo ./enable-dev-blue-green.sh`를 실행한다. 이 스크립트는 기존 설정과 이미지 정보를 백업하고 현재 이미지로 Blue 슬롯을 시작한다. 기존 서버에 진행 중인 슬롯 전환이나 이전 파일럿의 슬롯 설정이 남아 있으면 먼저 해당 상태를 확인한다.
3. 스크립트는 외부 HTTPS 응답의 슬롯 헤더, 서비스 API, Sales에서 Item으로 가는 내부 경로를 확인한 뒤 `blue-green/enabled`를 생성한다. 이관 도중 오류가 나면 백업한 설정과 기존 컨테이너를 복구한다.

**배포와 복구**

기존 Jenkins Job과 SSM 문서 `ERP-DeployServiceDev`를 사용한다. 호스트의 배포 락으로 동시에 한 서비스만 전환한다. 배포 전 `blue-green/<서비스>.min-available-mib`와 호스트의 가용 메모리를 비교한다. 트래픽과 JVM 메모리 설정이 달라지면 이관 시 기록한 임계값도 다시 측정한다.

후보 슬롯이 준비되면 직접 헬스 체크와 API 검증을 거쳐 라우팅을 바꾼다. 외부에서 Gateway와 대상 서비스의 슬롯 헤더 및 응답을 확인하고, Nginx가 기존 연결 처리를 마치면 이전 슬롯을 중지한다. Gateway는 Jenkins의 Swagger Execute까지 통과한 뒤 확정한다. Sales에 업무 API 명세가 없는 릴리스는 업무 API 미검증으로 표시한다.

전환이 중단되면 Gateway는 `RECHECK_GATEWAY`로 재개한다. 업무 서비스는 SSM의 `operation=pending`과 해당 서비스 이름으로 전환 기록을 복구한다. 이전 슬롯으로 돌아가도 공유 데이터베이스에 이미 반영된 업무 데이터는 유지된다.

**격리 검증**

`python3 -B ci/test-blue-green.py RecoveryTest`로 중단 복구와 메모리 차단을 확인한다. 로컬 Gateway·Item 이미지가 있으면 `BG_TEST_GATEWAY=<gateway 이미지> BG_TEST_ITEM=<item 이미지> python3 -B ci/test-blue-green.py`로 격리 Compose 프로젝트에서 슬롯 전환과 내부 라우팅을 검사한다.
