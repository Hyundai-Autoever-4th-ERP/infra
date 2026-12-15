# 개발 서버에서 장애 원인 찾기

[Grafana 대시보드](dashboards/overview.json)에서 왼쪽 위의 **Gateway 지표 수집**부터 확인한다. 여기가 끊기면 Redis 상태도 알 수 없다. 이어서 **Redis 차단 키 조회**와 **서비스 상태**를 확인한다.

| 증상 | 확인할 곳 |
| --- | --- |
| Gateway 지표가 1분 이상 끊김 | 활성 슬롯과 `127.0.0.1:19091/actuator/prometheus` 응답을 확인한다. 내부 Nginx가 외부 요청과 같은 슬롯 설정을 읽는다. |
| Redis 조회가 45초 이상 실패 | Gateway 전용 계정의 연결과 차단 키 조회 권한을 확인한다. 15초마다 `EXISTS blocked:infra-check`를 실행하며 키가 없어도 명령이 성공하면 정상이다. |
| 특정 서비스만 1분 이상 실패 | 공개 도메인의 해당 `/health/서비스명`과 서비스 로그를 확인한다. 6개가 함께 실패하면 DNS, TLS와 Nginx도 확인한다. |
| 최근 5분간 같은 경로에서 5xx가 3건 이상 발생하고 30초간 지속 | 사용자에게 응답 헤더의 `X-Request-Id`만 받아 Gateway 로그의 `requestId`로 찾는다. 연동한 서비스에서는 같은 값으로 요청을 따라갈 수 있다. |

경보 상태는 Prometheus의 `/alerts`에서 확인한다. 외부 메시지는 발송하지 않는다. 응답 시간 패널은 Gateway가 응답을 시작할 때까지 걸린 시간을 보여 준다. 스트림을 열어 둔 시간은 제외한다.

## 대시보드 열기

네 개 포트는 EC2 내부의 `127.0.0.1`에만 열려 있다. AWS 세션 권한이 있는 개발자는 터미널에서 아래 명령을 실행하고 [로컬 Grafana](http://127.0.0.1:13000/d/erp-dev)를 연다. Prometheus는 양쪽 포트를 `19090`으로 바꿔 접속한다.

```sh
aws ssm start-session --target "$ERP_DEV_INSTANCE_ID" \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["13000"],"localPortNumber":["13000"]}'
```

초기 관리자 암호는 서버의 `/opt/erp/.monitoring/grafana-password`에 한 번 생성한다. 관리자는 별도 열람 계정을 발급한다. 비밀번호나 토큰을 채팅, Jenkins 출력, 저장소에 복사하지 않는다.

## 설치와 검증

1. 해당 버전의 `compose.dev.yaml`과 `monitoring/`을 개발 EC2의 `/opt/erp`에 반영한다. Jenkins에서 같은 커밋의 Gateway를 배포한다.
2. 슬롯 전환이 끝난 뒤 서버에서 관리자 권한으로 아래 명령을 실행한다. 모니터링 컨테이너만 재생성하고 기존 데이터 볼륨을 유지한다.
3. 마지막 줄에서 패널 9개, 데이터 소스, Redis 조회와 6개 서비스가 모두 통과했는지 확인한다.

```sh
cd /opt/erp/monitoring
./activate.sh
./verify.sh
```

설치 전에는 저장소 루트에서 `sh ci/check-monitoring.sh`로 수집 설정과 경보 규칙을 검사할 수 있다. 모니터링만 중지할 때는 같은 서버 디렉터리에서 `GRAFANA_PASSWORD_FILE=/opt/erp/.monitoring/grafana-password docker compose stop`을 실행한다.

## 용량과 한계

세 컨테이너의 메모리 제한 합계는 640 MiB, CPU 제한 합계는 0.7코어다. Prometheus 보존 기간은 최대 48시간이며 블록 용량은 180 MB를 목표로 한다. 쓰기 로그(WAL), 현재 수집 중인 데이터, 이미지와 Grafana 저장 공간도 고려한다. `df -h /`와 `docker stats --no-stream`으로 실제 여유를 확인한다.

서비스와 같은 개발 EC2에 있으므로 인스턴스가 멈추면 이 대시보드도 함께 멈춘다. 인스턴스 중단 감지는 외부 상태 점검이 필요하다.
