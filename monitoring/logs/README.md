# 요청 ID로 장애 범위 좁히기

[Grafana 요청 추적과 서비스 로그](https://cog-monitor.duckdns.org/d/erp-logs)에서 오류가 난 시점과 서비스를 확인한다. 로그가 비어 있으면 먼저 **최근 2분 수집 횟수**를 확인한다. 수집 자체가 끊겼을 수 있다.

## 부품 조회가 503으로 실패했다면

1. 응답 헤더의 `X-Request-Id` 32자리와 발생 시각을 확인한다. 로그인 토큰, 쿠키, 요청 본문은 공유하지 않는다.
2. 대시보드 오른쪽 위에서 발생 시각을 포함하도록 범위를 설정하고 **요청 ID**를 붙여 넣은 뒤 Enter를 누른다. 해당 필터는 **Gateway 요청과 응답**에만 적용된다.
3. 예를 들어 `503 · GET item · 42 ms · green`이면 Gateway의 green 슬롯이 부품 경로를 선택했고 42ms 뒤에 503 응답을 시작했다. 이 정보만으로 부품 서버가 응답을 거부했는지, 그 전에 Gateway가 요청을 차단했는지는 구별할 수 없다.
4. **서비스**에서 `gateway`와 `item`을 선택해 같은 시각의 오류와 예외 유형을 비교한다. 두 서비스의 활성 슬롯은 서로 다를 수 있다. 시간대가 겹친다는 이유만으로 같은 요청의 오류로 판단하지 않는다.
5. **수집 누락 가능성이 있는 구간**에 행이 있으면 조회 실패와 수집 상한을 확인한다. 요청 수나 오류율은 [개발 서버 개요](https://cog-monitor.duckdns.org/d/erp-dev)에서 확인한다. 예외 하나가 여러 줄로 집계될 수 있다.

## 수집 범위

호스트의 [수집기](alloy-export.py)가 약 15초마다 Docker 로그를 읽고 허용한 필드만 파일에 남긴다. [Alloy](alloy.config)가 이 파일을 읽어 [Loki](loki.yaml)에 전달하고 Grafana가 조회한다. Alloy와 Loki에는 Docker 소켓과 원본 로그 디렉터리를 연결하지 않는다.

| 대상 | 남기는 정보 |
| --- | --- |
| Gateway | 요청 ID, HTTP 메서드, 경로 이름, 상태 코드, 응답을 시작하기까지 걸린 시간(ms) |
| Gateway와 6개 업무 서비스 | 서비스, 슬롯, 시각, Spring 경고·오류 수준과 허용 목록에 있는 Java 예외 이름 |
| 수집기 | 대상 컨테이너 수, 수집 건수, 조회 실패 수, 읽기 상한에 도달한 컨테이너 수, 저장 한도를 넘어 제외한 이벤트 수 |

- URL, 본문, 계정 정보, 예외 메시지, 스택 원문은 전송하지 않는다. 요청 ID는 검색할 때만 쓰고 인덱스 라벨에서 제외한다.
- 첫 실행은 최근 1분, 재시작은 직전 처리 시각부터 최대 5분을 확인한다. 슬롯 전환으로 삭제된 컨테이너, 읽기 실패, 장기 중단 구간은 누락될 수 있다.
- 한 번에 컨테이너마다 최근 2,000줄까지 읽고 전체 1,200건까지 저장한다. 초과 시 경고·오류와 4xx·5xx를 우선하고 같은 우선순위에서는 최근 기록을 남긴다.
- 임시 파일은 2MiB 이상이면 다음 수집부터 새 파일에 기록한다. 최대 4개를 유지하며 마지막 기록 후 1시간이 지나면 다음 수집 때 삭제한다. 남은 공간이 2GiB 미만이면 수집을 중지하고 여유 공간이 생기면 재개한다.
- Loki 조회와 보존 기간은 24시간이다. [Loki의 보존 처리](https://grafana.com/docs/loki/latest/operations/storage/retention/)는 비동기로 동작한다. 조회 기간이 끝난 데이터는 정리 작업과 삭제 대기를 거쳐 디스크에서 사라진다.

## 운영자 확인 절차

[배포 파일](../README.md#배포-파일-준비)을 복사한 뒤 개발 EC2의 `/opt/erp/monitoring`에서 관리자 권한으로 실행한다. [설치 스크립트](alloy-install.sh)는 `erp-logs` Compose 프로젝트와 수집용 systemd 타이머를 구성한다. 서버 재부팅 뒤에도 자동으로 시작한다. Grafana 최초 연동 시에는 [모니터링 설치 절차](../README.md#최초-설치와-검증)로 데이터 소스를 적용한다. 아래 상태 확인은 시작 후 약 30초 뒤 실행한다.

```sh
cd /opt/erp/monitoring
./alloy-install.sh
systemctl is-active erp-alloy-export.timer
systemctl status erp-alloy-export.service --no-pager
docker compose -f compose.logs.yaml ps
curl -fsS http://127.0.0.1:12345/-/ready
curl -fsS http://127.0.0.1:13100/ready
curl -fsSG http://127.0.0.1:13100/loki/api/v1/query_range \
  --data-urlencode 'query={job="erp",kind="scan"}' --data-urlencode limit=1
```

타이머는 `active`여야 한다. 수집기는 실행 후 종료하므로 마지막 종료 코드가 `0/SUCCESS`인지 확인한다. 수집 결과가 없으면 `df -h /var/lib/erp-logs`와 `journalctl -u erp-alloy-export.service -n 20`을 확인한다. Loki HTTP 13100, gRPC 19095와 Alloy 12345는 모두 EC2의 루프백 주소에만 연결한다.

수집을 멈추려면 `systemctl disable --now erp-alloy-export.timer`로 예약 실행을 중단하고 `docker compose -f compose.logs.yaml stop`을 실행한다. 다시 시작할 때는 설치 스크립트를 실행한다. 데이터와 수집 위치는 `/var/lib/erp-logs`에 유지된다.

변경한 설정은 저장소 루트에서 `sh ci/monitoring/test-logs.sh`로 검증한다. 격리한 Docker 네트워크에서 합성 로그를 넣어 민감정보 제외, 수집량 제한, 파일 교체, 포트 바인딩, Alloy 전송과 대시보드의 실제 Loki 쿼리를 확인한다.
