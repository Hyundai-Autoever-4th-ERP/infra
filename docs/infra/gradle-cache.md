# Jenkins는 왜 같은 Gradle 파일을 다시 받았을까?

부품 서비스 빌드가 끝나면 Jenkins는 빌드 컨테이너와 테스트용 PostgreSQL을 지운다. 다음 빌드가 직전 테스트의 데이터에 영향을 받지 않게 하는 구조다. 그런데 내려받은 Gradle 파일도 컨테이너 안에 있었다. 소스 한 줄만 바꿔 다시 빌드해도 지난번 다운로드를 재사용할 곳이 없었다.

다음 빌드에 필요한 건 지난 테스트의 DB나 컴파일 결과가 아니라 Gradle이 이미 받아 둔 파일이었다. 그래서 `main`과 `develop` 빌드에서만 `GRADLE_USER_HOME`을 Docker 볼륨에 연결했다. 부품 서비스의 `develop` 빌드는 `gradle-erp-item-develop`을 다시 쓰고, 알림 서비스나 `main` 빌드는 각자의 볼륨을 쓴다.

모든 기능 브랜치에 볼륨을 만들면 브랜치가 늘 때마다 Jenkins 서버에 남는 볼륨도 늘어난다. 오래 쓰는 두 브랜치로 범위를 좁힌 이유다. 소스는 매번 해당 커밋에서 새로 꺼내고, 빌드 명령도 여전히 `clean build`다. [캐시 적용 전후 비교](https://github.com/Hyundai-Autoever-4th-ERP/infra/commit/8cff25f05ebaee136b547dc287293b2db72501c8)
