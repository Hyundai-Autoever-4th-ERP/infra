# 주문과 재고 알림 전송

[발송·재시도](relay.py) · [수신자 조회](recipients.sql) · [전송기 실행 설정](compose.yaml) · [중복·실패 테스트](test_relay.py)

주문이 바뀌면 해당 DB 트리거가 같은 트랜잭션에서 `notification_outbox`에 기록한다. 롤백 시 알림도 취소된다. 알림 기록 자체가 실패하면 업무 처리를 계속하고 PostgreSQL에 경고가 남는다. 이 경우에는 재시도할 행이 없어 DB 경고를 별도로 확인해야 한다.

| 업무 변경 | 받는 사람 |
|---|---|
| 지점에서 발주 요청 | 활성 본사 관리자 |
| 승인·반려·출고·지점 도착 | 요청자 |
| 구매 발주 확정 | 작성자 |
| 구매 입고 완료·안전재고 미만 전환 | 활성 본사 직원 |

판매·구매·재고 전송기는 각자 대기열에서 이벤트를 하나씩 처리한다. 처리할 이벤트가 없으면 2초 후 다시 확인한다. 역할별 사번은 첫 전송 전에 저장한다. 요청자와 작성자는 주문에 기록된 사번을 쓴다. 장애 후 재전송할 때도 수신자, 발생 시각, 이벤트 ID가 유지된다. 한 수신자에게 보낸 뒤 응답이 끊겨도 알림 서비스가 같은 알림을 중복 저장하지 않는다.

## 개발 서버 적용 순서

1. 판매·구매·재고의 스키마에서 Outbox 테이블과 트리거를 적용한다. 구매는 SQL 자동 초기화가 꺼져 있다. 과거 주문은 다시 발송하지 않는다.
2. Auth DB 소유자로 [recipients.sql](recipients.sql)을 적용한다. 세 DB와 Auth가 같은 PostgreSQL 클러스터에 있어야 한다. 역할별 뷰만 공개한다. 각 도메인 전송기에는 해당 앱 DB 계정을 사용한다.
3. 서버의 권한 600인 `/opt/erp/.env`에 `NOTIFICATION_PUBLISHERS=erp-sales,erp-inventory,erp-procurement`와 `NOTIFICATION_SALES_KEY`, `NOTIFICATION_INVENTORY_KEY`, `NOTIFICATION_PROCUREMENT_KEY`를 설정한다. 각 키는 독립적인 난수 32바이트를 16진수로 인코딩한다. 기존 환경에서 판매 경로를 처음 추가할 때는 도메인 라우터에 `notify-in-sales`와 `notify-out-sales`를 연결한다. 현재 활성 알림 슬롯에도 `notify-out-sales`를 연결한다. [Compose 설정](../compose.blue-green.yaml)의 DNS 별칭을 유지한다.
   - 알림 배포 전에 활성 슬롯을 유지한 채 [라우팅 생성기](../deploy/blue-green.py)의 `route("erp-notification", 활성슬롯)` 결과와 기존 파일을 비교한다. 판매 리스너 한 개만 추가되는지 확인한 뒤 같은 슬롯으로 `switch`를 실행한다. 다른 변경이나 진행 중인 배포가 있으면 먼저 원인을 확인한다.
   - 이전 파일을 그대로 두면 다음 배포의 활성 슬롯 검사에서 `Unrecognized route for erp-notification` 오류가 발생한다. 알림 목록과 현재 슬롯의 응답 헤더를 확인한 뒤 배포를 재개한다.
4. 알림 서비스를 새 설정으로 배포하고 각 발신 전용 망에서 `http://erp-notification:8086/actuator/health`를 확인한다. 발신 요청은 Gateway를 거치지 않는다.
5. 개발 EC2의 Buildx 0.12에서는 Compose 빌드가 실패하므로 아래처럼 이미지를 한 번 빌드한 뒤 세 전송기에 사용한다. 일부만 연결할 때는 마지막 명령 끝에 준비된 서비스 이름만 지정한다.

```sh
cd /opt/erp/outbox
docker build -t erp-relays-sales -t erp-relays-inventory -t erp-relays-procurement .
docker compose --env-file ../.env up -d --no-build
```

중단은 같은 위치에서 `docker compose --env-file ../.env stop`을 실행한다. 대기 행은 DB에 남는다.

## 2026년 12월 17일 검증

- 개발 서버에서 테스트 주문과 재고를 변경해 판매 5종, 구매 2종, 재고 1종을 확인했다. 역할별 단체 발송은 테스트 사번으로 제한했다. 세 DB에서 모두 첫 시도에 SENT로 바뀌었다.
- 별도의 승인 대기 주문을 준비해 본사 계정으로 실제 승인 API를 호출했다. 재고 3개가 예약됐고 응답을 받은 뒤 1.62초 만에 요청자의 알림함에서 승인 알림 1건을 확인했다. 같은 주문을 다시 승인하면 409가 반환되고 알림은 늘지 않았다. 이 시간은 한 번의 관찰값이다.
- 읽은 승인 알림을 다시 전송해 전체 8건, 미확인 7건과 최초 읽음 시각이 유지되는지 확인했다. 검증 후 임시 계정과 업무 데이터, 알림을 삭제했다.
- 로컬에서 알림 서비스가 중단된 동안 29건을 보냈다. 복구 후 여러 수신자에게 전달된 알림은 총 47건이었다. 전체를 다시 전송해도 47건으로 유지됐다.

## 실패 확인

[Grafana Outbox](https://cog-monitor.duckdns.org/d/erp-outbox)에서 서비스별 연결과 가장 오래 대기한 시간을 본다. 미연결은 대기열 0건과 구분한다.

- 구매·재고·판매 전송기가 모두 실행 중인지 확인한다. 중지된 전송기는 해당 서비스의 컨테이너 상태와 종료 로그부터 확인한다.
- 전송기는 대기열에 처리할 알림이 없어도 DB 조회 성공 시각을 갱신한다. 실행 중인데 마지막 조회 후 150초가 넘었다면 DB 연결과 장시간 진행 중인 전송을 확인한다. 시각은 컨테이너의 임시 파일에만 기록하며 전송기를 다시 만들면 첫 조회 전까지 확인 불가로 표시된다.
- 전송 도중 중단되면 90초 후 다른 작업이 다시 가져간다. 실패 시 대기 시간을 2초에서 최대 300초까지 늘리고 10번째 실패에 FAILED로 남긴다.
- `HTTPError401`은 발신자·전용 키·네트워크, `HTTPError403`은 발신 허용 목록과 이벤트 종류, `LookupError`는 수신 가능한 사번, `HTTPError409`는 같은 키로 저장된 기존 내용을 확인한다.
- 원인을 해결한 뒤 해당 도메인 DB에서 대상 한 건만 복구한다. psql 변수 `event_id`에 확인한 ID를 지정한다.

```sql
UPDATE notification_outbox
SET status = 'RETRY', attempt_count = 0, next_attempt_at = now(), last_error = NULL
WHERE status = 'FAILED' AND event_id = :'event_id';
```

단위 테스트는 [Dockerfile](Dockerfile)과 같은 psycopg 환경을 준비한 뒤 로컬 저장소 루트에서 `python -m unittest discover -s outbox`로 실행한다.

## 단체 알림의 일부가 실패하면

전송 스레드가 각자 HTTP 연결을 재사용한다. 한 이벤트에서 최대 4명씩 보내며 같은 묶음의 응답을 모두 확인한 뒤 다음 묶음으로 넘어간다. 실패한 묶음이 있으면 같은 프로세스 안에서는 이미 확인된 수신자를 건너뛴다. 최근 실패 이벤트 128건까지만 기억하므로 재시작이나 캐시 제거 뒤에는 같은 이벤트가 다시 전달될 수 있다. 최종 중복 방지는 알림함의 이벤트 ID와 수신자 조합이 담당한다.
