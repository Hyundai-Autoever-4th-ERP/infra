# 현대파츠 ERP 인프라

자동차 부품 ERP의 API Gateway, 개발 서버 구성과 Jenkins 공통 파이프라인을 관리한다. 여섯 도메인은 각각의 저장소에서 개발하고, 개발 서버에서는 동일한 HTTPS 주소를 통해 API를 제공하도록 구성했다.

## 개발 환경 아키텍처

```mermaid
flowchart LR
    Client["프론트엔드"] -->|HTTPS| Nginx
    subgraph EC2["개발 EC2 · erp-dev"]
        Nginx["NGINX"] --> Gateway["Spring Cloud Gateway"]
        Gateway -->|API 경로별 라우팅| Services["도메인 컨테이너 6개<br/>인증 · 부품 · 재고 · 구매 · 판매 · 알림"]
    end
    Services -->|서비스별 DB 계정| DB[("Amazon RDS for PostgreSQL<br/>인스턴스 1개 · 데이터베이스 6개")]
```

예를 들어 부품 목록 요청인 `GET /api/v1/items`는 NGINX에서 HTTPS 연결을 처리한 뒤 Gateway로 전달된다. Gateway는 요청 경로에 따라 `erp-item:8082`로 전달하며, 브라우저의 교차 출처 요청(CORS)도 여기서 관리한다. 개발 환경에서는 서비스마다 컨테이너와 데이터베이스를 분리하고, EC2와 RDS 인스턴스는 공유한다. [Gateway 라우팅](api-gateway/src/main/resources/application.yml) · [개발 서버 Compose](compose.dev.yaml)

개발 서버의 [통합 Swagger UI](https://3.35.239.80/swagger-ui/index.html)에서 도메인을 선택하면 해당 서비스의 API를 확인하고 호출할 수 있다. 로컬 Gateway도 같은 경로를 사용한다.

## 빌드와 배포

- **도메인 CI** — Jenkins가 임시 PostgreSQL을 준비하고 해당 저장소의 Gradle 테스트와 빌드를 실행한다. 여섯 저장소가 같은 파이프라인을 사용한다. [공통 파이프라인](vars/erpService.groovy)
- **개발 서버 CD** — `main` 빌드가 성공하고 배포 대상이 설정돼 있으면 이미지를 Amazon ECR에 올린다. Jenkins가 AWS Systems Manager로 배포를 요청하면 EC2는 해당 도메인 컨테이너만 교체한다. [배포 요청](resources/erp/deploy-dev.sh)
- **배포 확인** — 컨테이너가 `UP`이면 외부 HTTPS로 해당 서비스 명세를 조회한다. 구매와 Gateway 배포 시 공급사 목록까지 확인한 뒤 digest를 기록한다. 실패하면 직전 이미지로 복구하고 헬스체크 결과를 남긴다. [배포 스크립트](deploy/deploy-service.sh)

### 개발 EC2 수동 배포

Jenkins의 `erp-dev-release`에서 서비스와 전체 커밋 SHA를 선택한다. 도메인은 `develop`에 머지된 커밋, Gateway는 `infra`의 `main` 또는 `develop`에 포함된 커밋을 사용한다. 실패한 빌드에서는 배포를 중단한다. 배포 이력에는 서비스, 커밋, ECR digest가 남는다. [Jenkinsfile.dev](Jenkinsfile.dev)

최초 적용 시 운영자는 EC2의 `/opt/erp`에 이 버전의 `compose.dev.yaml`, `deploy-service.sh`, `check-dev-api.sh`를 설치하고 두 스크립트에 실행 권한을 준다. SSM 문서 `ERP-DeployServiceDev`의 기본 버전을 [서비스 허용 목록](deploy/ssm-dev.json)과 맞춘다. Jenkins Job은 infra의 main에서 `Jenkinsfile.dev`를 읽도록 설정한다.

팀 연동 중 개발 EC2에서 [observe-dev.sh](deploy/observe-dev.sh)를 실행하면 가용 메모리, 스왑, 컨테이너별 사용량, 공급사 API 응답 시간을 한 번에 볼 수 있다.

## 로컬 개발

로컬 Compose는 Gateway와 PostgreSQL을 제공한다. 담당 도메인 앱은 각 저장소에서 실행하고, 통합 요청은 로컬 Gateway(`localhost:8080`)로 보낸다. [로컬 Compose](compose.yaml)

팀원별 실행 방법과 개발 서버 기동 순서는 [인프라 운영 가이드](https://app.notion.com/p/4246da9ae26a8155865dc26bada91738)에 정리했다.
