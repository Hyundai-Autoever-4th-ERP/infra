# API Gateway

[application.yml](src/main/resources/application.yml)에서 서비스별 경로와 CORS 허용 출처를 확인할 수 있다. 요청을 처리하는 코드는 [GatewayApplication](src/main/java/erp/gateway/GatewayApplication.java) 아래 세 패키지로 나뉜다.

| 확인할 동작 | 코드 |
| --- | --- |
| 로그인한 직원의 토큰 검사, 계정 정지 확인, 실시간 알림 연결 차단 | [auth](src/main/java/erp/gateway/auth/) |
| 통합 Swagger의 공개 주소와 등록 응답의 `Location` 변환 | [routing](src/main/java/erp/gateway/routing/) |
| 요청 ID 발급, 인증과 서비스 호출에 걸린 시간 기록 | [observability](src/main/java/erp/gateway/observability/) |
| Swagger 화면과 로그인 처리 | [static/swagger-ui](src/main/resources/static/swagger-ui/) |

## 변경 후 확인

저장소 루트에서 JDK 25로 `./gradlew :api-gateway:check`를 실행한다. [경로·권한 테스트](src/test/java/erp/gateway/DomainRouteTest.java)와 [실시간 연결 테스트](src/test/java/erp/gateway/auth/StreamAccessFilterTest.java)가 함께 실행된다.

이미지를 빌드한 뒤에는 [Gateway와 Redis 연결 검사](../ci/gateway/check-gateway.sh)를 실행한다. 개발 서버의 CORS와 Swagger는 [Jenkins 배포 단계](../Jenkinsfile.dev)에서 검사한다.
