# 주문과 재고 알림 전송

주문이 바뀌면 해당 DB 트리거가 같은 트랜잭션에서 `notification_outbox`에 기록한다. 롤백 시 알림도 취소된다. 알림 기록 자체가 실패하면 업무 처리를 계속하고 PostgreSQL에 경고가 남는다. 이 경우에는 재시도할 행이 없어 DB 경고를 별도로 확인해야 한다.

| 업무 변경 | 받는 사람 |
|---|---|
| 지점에서 발주 요청 | 활성 본사 관리자 |
| 승인·반려·출고·지점 도착 | 요청자 |
| 구매 발주 확정 | 작성자 |
| 구매 입고 완료·안전재고 미만 전환 | 활성 본사 직원 |

판매·구매·재고별 전송기가 2초마다 대기열을 확인한다. 역할별 사번은 첫 전송 전에 저장한다. 요청자와 작성자는 주문에 기록된 사번을 쓴다. 장애 후 재전송할 때도 수신자, 발생 시각, 이벤트 ID가 유지된다. 한 수신자에게 보낸 뒤 응답이 끊겨도 알림 서비스가 같은 알림을 중복 저장하지 않는다.

## 개발 서버 적용 순서

1. 판매·구매·재고의 스키마에서 Outbox 테이블과 트리거를 적용한다. 구매는 SQL 자동 초기화가 꺼져 있다. 과거 주문은 다시 발송하지 않는다.
2. Auth DB 소유자로 [recipients.sql](recipients.sql)을 적용한다. 세 DB와 Auth가 같은 PostgreSQL 클러스터에 있어야 한다. 역할별 뷰만 공개한다. 각 도메인 전송기에는 해당 앱 DB 계정을 사용한다.
3. 서버의 권한 600인 `/opt/erp/.env`에 `NOTIFICATION_PUBLISHERS=erp-sales,erp-inventory,erp-procurement`와 `NOTIFICATION_SALES_KEY`, `NOTIFICATION_INVENTORY_KEY`, `NOTIFICATION_PROCUREMENT_KEY`를 설정한다. 각 키는 독립적인 난수 32바이트를 16진수로 인코딩한다. 기존 환경에서는 도메인 라우터에 판매용 내부 망 두 개를 먼저 연결한다.
4. 알림 서비스를 새 설정으로 배포하고 각 발신 전용 망에서 `http://erp-notification:8086/actuator/health`를 확인한다. 발신 요청은 Gateway를 거치지 않는다.
5. `/opt/erp/outbox`에서 `docker compose --env-file ../.env up -d --build`를 실행한다. 일부만 연결할 때는 명령 끝에 준비된 서비스 이름만 지정한다. 중단은 같은 위치에서 `docker compose --env-file ../.env stop`을 실행한다. 대기 행은 DB에 남는다.

## 실패 확인

[Grafana Outbox](https://cog-monitor.duckdns.org/d/erp-outbox)에서 서비스별 연결과 가장 오래 대기한 시간을 본다. 미연결은 대기열 0건과 구분한다.

- 전송 도중 중단되면 90초 후 다른 작업이 다시 가져간다. 실패 시 대기 시간을 2초에서 최대 300초까지 늘리고 10번째 실패에 FAILED로 남긴다.
- `HTTPError401`은 발신자·전용 키·네트워크, `HTTPError403`은 발신 허용 목록과 이벤트 종류, `LookupError`는 수신 가능한 사번, `HTTPError409`는 같은 키로 저장된 기존 내용을 확인한다.
- 원인을 해결한 뒤 해당 도메인 DB에서 대상 한 건만 복구한다. psql 변수 `event_id`에 확인한 ID를 지정한다.

```sql
UPDATE notification_outbox
SET status = 'RETRY', attempt_count = 0, next_attempt_at = now(), last_error = NULL
WHERE status = 'FAILED' AND event_id = :'event_id';
```

단위 테스트는 Dockerfile과 같은 psycopg 환경에서 `python -m unittest discover -s outbox`로 실행한다.
