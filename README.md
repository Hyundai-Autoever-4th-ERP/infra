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

Swagger 검사 중 Jenkins가 꺼지면 `erp-dev-release`에서 `api-gateway`와 `RECHECK_GATEWAY`를 선택한다. 커밋 입력 없이 중단된 작업을 이어간다. 새 컨테이너가 실행 중이면 API와 Swagger 검사를 이어가고, 교체 전에 멈췄거나 복구 중이면 배포 시작 시 기록한 마지막 정상 이미지를 복원한다. 복구 기록은 헬스체크와 공급사 조회가 모두 성공해야 완료된다.

`erp-sql-restart`는 Jenkins 기동 중 10분마다 여섯 도메인의 팀 브랜치 PR을 조회한다. 앱 리소스의 SQL이 변경된 PR은 임시 PostgreSQL에서 앱을 두 번 기동하고 업무 데이터와 시드 행이 유지되는지 검사한다. PR의 SQL 재기동 검사에서 Details를 열면 해당 빌드 로그를 볼 수 있다. Jenkins EC2가 중지되면 새 검사는 시작되지 않고 GitHub에는 마지막 보고가 남는다. 기동 후 다음 스캔에서 중단된 검사를 처음부터 실행한다.

도메인 `main`의 기본 배포 대상은 개발 EC2다. EKS 시연은 `DEPLOY`를 선택한다. 개발 EC2 단계를 건너뛰며, `EKS_DIGEST`에 검증한 이미지 digest를 입력하면 해당 서비스의 ECR에서 확인한 뒤 그 이미지로 배포한다.

최초 적용 시 운영자는 EC2의 `/opt/erp`에 이 버전의 `compose.dev.yaml`, `deploy-service.sh`, `check-dev-api.sh`를 설치하고 두 스크립트에 실행 권한을 준다. SSM 문서 `ERP-DeployServiceDev`의 기본 버전을 [서비스 허용 목록](deploy/ssm-dev.json)과 맞춘다. Jenkins Job은 infra의 main에서 `Jenkinsfile.dev`를 읽도록 설정한다.

Gateway와 Auth에는 같은 환경의 `JWT_SECRET`을 전달한다. 구매 배포 검사는 EC2의 `/opt/erp/smoke-headers/procurement-login.json`(root 전용 0600)에서 HQ_STAFF 검증 계정의 `employeeNumber`와 `password`를 읽어 로그인한다. Jenkins의 Swagger 검사는 같은 역할의 Username with password 자격 증명 `erp-swagger-hq-staff`를 사용한다. 로컬 Gateway를 실행할 때도 로컬 Auth와 같은 키를 환경 변수로 지정한다.

Auth 배포 전 EC2의 `/opt/erp/.env`에 개발 전용 `JWT_SECRET`을 설정한다. 이 키는 재배포 후에도 유지한다. 로그인 검사는 `/opt/erp/smoke-headers/auth-login.json`에서 검증용 일반 계정의 `employeeNumber`와 `password`를 읽는다. 이 파일은 root 전용(0600)으로 보관한다. 알림 이벤트 연동 시 `NOTIFICATION_PUBLISHERS`에는 발행을 허용한 서비스의 토큰 주체만 쉼표로 구분해 지정한다.


팀 연동 중 개발 EC2에서 [observe-dev.sh](deploy/observe-dev.sh)를 실행하면 가용 메모리, 스왑, 컨테이너별 사용량, 공급사 API 응답 시간을 한 번에 볼 수 있다.

## 로컬 개발

로컬 Compose는 Gateway와 PostgreSQL을 제공한다. 담당 도메인 앱은 각 저장소에서 실행하고, 통합 요청은 로컬 Gateway(`localhost:8080`)로 보낸다. [로컬 Compose](compose.yaml)

팀원별 실행 방법과 개발 서버 기동 순서는 [인프라 운영 가이드](https://app.notion.com/p/4246da9ae26a8155865dc26bada91738)에 정리했다.

### 개발 EC2 디스크와 메모리

서비스를 교체할 때 Jenkins 콘솔에 가용 메모리, 스왑, 컨테이너별 사용량과 공급사 조회 시간이 기록된다. 컨테이너 로그는 다음 배포부터 10MB 파일 3개로 순환한다.

배포 검증을 통과한 이미지는 서비스별로 로컬 태그 `erp-rollback/<서비스>:accepted`에 보관하고 이전 이미지는 `:previous`에 보관한다. Gateway는 Swagger 검증까지 통과해야 태그가 갱신된다. EC2의 /opt/erp에서 아래 명령으로 정리 후보를 조회할 수 있다. 두 보관 태그가 모두 생긴 서비스 중 생성 후 7일이 지난 이미지가 대상이며, 컨테이너와 배포·복구 기록에서 참조하는 이미지는 제외한다.

```sh
. ./registry.env
./list-old-images.py "$DEV_ECR_REGISTRY"
```

### Jenkins 실패 확인

도메인 및 infra의 main·develop 빌드, 개발 배포와 SQL 재기동 잡은 실패 시 빌드 설명에 원인을 표시한다. Jenkinsfile 컴파일 오류는 단계 실행 전에 발생하므로 컨트롤러의 `jenkins/init.groovy.d/erp-failure-summary.groovy`가 완료 이벤트에서 처리한다. 컨트롤러 재구축 시 이 파일을 `JENKINS_HOME/init.groovy.d/`에 설치한다. 분류되지 않은 오류는 해당 빌드의 Console Output에서 확인한다.

infra 빌드는 Gateway 이미지를 만들기 전에 도메인 공통 파이프라인, 개발 배포, SQL 재기동 파이프라인을 현재 Jenkins의 Declarative 검사기로 확인한다. Auth 배포는 검증 계정 파일을 먼저 읽어 필수 필드를 확인한 뒤 컨테이너 교체를 진행한다.
