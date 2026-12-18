# 서울 리전의 일회성 부하 테스트 환경

[로컬 준비 절차](../README.md)와 같은 버전을 사용한다. 앱 서버와 부하 발생기를 분리해 SSH 연결이 끊겨도 부하가 유지되도록 한다. 두 EC2가 같은 가용 영역에 있어 브라우저 측정값에 사무실에서 AWS로 접속할 때의 인터넷 지연은 포함되지 않는다.

## 생성

1. 개발 환경과 겹치지 않는 별도 스택을 만든다. `stack.json`에 서울 리전의 Ubuntu 24.04 amd64 이미지 ID, 일회용 키 페어 이름, 운영자 공인 IPv4 주소 한 개(`/32`), `erp250-lab-`으로 시작하는 새 DB 식별자, 무작위 40자리 16진수 암호를 전달한다. 암호는 권한 600인 임시 파라미터 파일로 전달한다.
2. CloudFormation 출력에서 AppPrivate, ClientPrivate와 DB 주소를 확인한다. App의 18443 포트는 Client 보안 그룹에만, 비공개 DB의 5432 포트는 두 EC2에만 허용한다. 개발 서버 인증서·시크릿·데이터를 복사하지 않는다.
3. 로컬에서 `stage.sh`로 만든 디렉터리에 들어가 `python3 "$P/sandbox.py"`를 실행한다. 그 아래 비공개 디렉터리에서 DB 암호를 `pw`로 저장하고 `python3 "$P/aws/prepare.py" "$AppPrivate" "$DB"`를 실행한다. 테스트 전용 인증서와 키는 `cert/server.pem`, `cert/key.pem`으로 만들고 인증서의 SAN에는 AppPrivate IP를 넣는다. 생성 파일은 커밋하지 않는다.

## 실행

각 호스트의 작업 위치는 `/home/ubuntu`다. 두 호스트에서 초기 패키지 설치 완료 표시인 `/tmp/ok`를 확인한다.

- **Client** — `requirements.txt`와 `client.sh`를 보내 ubuntu로 `bash client.sh`를 실행한다. 생성한 Python·JS 파일과 .pgpass(권한 600), init.sql, 테스트 직원용 password, 인증서 공개 부분, `remote-run.sh`를 전송한다. 새 DB인지 확인한 뒤 `PGSSLMODE=require psql -h "$DB" -U postgres -v ON_ERROR_STOP=1 -f init.sql`로 한 번만 초기화한다.
- **App** — JAR 7개, web, outbox, nginx.conf, 변환한 compose.json, cert, app.sh를 보낸다. metrics.sh는 로컬 PostgreSQL 컨테이너 확인 줄만 제외한다. `sudo docker build -t erp250-relay outbox` 후 `sudo systemd-run --unit=erpstack bash /home/ubuntu/app.sh`를 실행한다. 기동 로그와 디스크 잔량을 확인한다.
- **사전 검증** — Client에서 `venv/bin/python races.py`를 실행하고 Chrome 실행 경로를 remote-run.sh와 같이 설정해 `venv/bin/python run.py --smoke`로 주문번호와 화면을 대조한다. 재고 불일치나 외부 수신자가 있으면 중단한다.
- **본 실행** — Client에서 `sudo systemd-run --unit=erp250 --uid=ubuntu -p LimitNOFILE=8192 bash /home/ubuntu/remote-run.sh`를 실행한다. `journalctl -u erp250`과 complete 파일에서 종료 코드를 확인한다. 99는 업무 오류가 기준을 넘은 경우다. 종료 후 20초 시점의 DB와 시작 기록을 비교한다.

## 정리

App의 Grafana는 로컬 18301 포트로만 제공한다. SSH 터널을 통해 그래프를 저장하고, App의 app-stats.log와 Client의 결과 파일을 회수한다. **EC2의 100분 후 종료 예약은 RDS를 정리하지 않는다.** 일회성 스택을 삭제하고 DELETE_COMPLETE와 DB 삭제를 확인한 뒤 임시 키 페어도 삭제한다. 이 스택의 DB는 삭제 시 스냅샷을 남기지 않는다.
