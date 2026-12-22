# Jenkins 검사

[기본 빌드](../Jenkinsfile)가 실패하면 콘솔의 첫 오류에서 스크립트 이름을 찾는다. 아래 명령은 모두 저장소 루트에서 실행한다.

| 확인할 내용 | 검사 위치 |
| --- | --- |
| 로그인 CORS, Swagger 실행, Gateway와 Redis 연결 | [gateway](gateway/) |
| 블루·그린 배포, 디스크 여유 공간, SSM 재시도 | [deploy](deploy/) |
| Prometheus 경보, Outbox 수집, 로그 전송 | [monitoring](monitoring/) |
| AWS 경보, 비용, RDS 복원, ECR 이미지 보관 | [aws](aws/) |
| 서비스별 SQL 변경 PR 탐색과 결과 등록 | [sql](sql/) · [SQL 검사 파이프라인](../Jenkinsfile.sql) |

## 로컬에서 다시 확인하기

[run-tests.sh](run-tests.sh)는 Jenkins의 Python 컨테이너에서 Node.js, curl을 사용한다. CORS와 배포 판정, 각 폴더의 Python 테스트, [부하 테스트 도구](../performance/business/)의 단위 테스트를 실행한다. 실제 부하를 발생시키거나 개발 서버에 배포하지 않는다.

```sh
sh ci/run-tests.sh
```

Jenkins 에이전트에서 따로 실행하는 검사는 필요한 것만 골라 실행한다. 모니터링과 DB 연결 풀 검사에는 Docker Compose가 필요하다. SSM 이력 검사는 Linux의 `flock`을 사용한다.

```sh
sh ci/monitoring/check-monitoring.sh
sh ci/deploy/test-pools.sh
sh ci/deploy/test-domain-recovery.sh
sh ci/deploy/test-ssm-deployment-history.sh
```

[Gateway 이미지 검사](gateway/check-gateway.sh)는 빌드한 이미지로 Redis 접근 권한과 기동 상태를 확인한다. 개발 서버의 실제 CORS·Swagger 검증과 이전 버전 복구는 [배포 파이프라인](../Jenkinsfile.dev)이 담당한다.
