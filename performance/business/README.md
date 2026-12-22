# 구매·판매 업무 부하 테스트

[업무 시나리오 계획](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/business-load-test-plan)을 실행하는 도구다. [AWS 전용 환경](aws/README.md)에서는 EC2 두 대와 비공개 RDS를 사용한다. 아래는 로컬에서 재현하는 절차다. 한 장비에서 앱과 부하 발생기를 함께 실행한다. 개발 서버와 공유 DB에 접속하지 않는다. 이 환경에서 측정한 시간은 EC2와 RDS의 성능을 보장하지 않는다.

## 작업별 파일

| 작업 | 시작할 곳 |
| --- | --- |
| 로컬 시험 실행 | [빌드](stage.sh) → [초기화](setup.sh) → [예비 실행](run.py) → [본 실행](launch.sh) |
| 대상 버전과 테스트 데이터 확인 | [environment](environment/)의 버전 목록과 [DB·컨테이너 설정](environment/sandbox.py) |
| 업무 흐름과 동시 요청 검증 | [scenarios](scenarios/)의 [k6 업무 시나리오](scenarios/business.js)와 [동시성 검사](scenarios/races.py) |
| 서버 지표 확인 | [metrics](metrics/)의 [Prometheus·Grafana 실행](metrics/metrics.sh)과 [DB 쿼리 통계](metrics/db-profile.sql) |
| 결과 분석 | [analysis](analysis/)의 [실행 전후 DB 집계](analysis/collect.py)와 [응답 시간·재고 대조](analysis/report.py) |
| AWS 시험 재현 | [전용 환경 구성](aws/README.md) · [12월 21일 교차 검증](aws/README.md#12월-21일-교차-검증) |

서버 없이 파일 경로와 집계 로직만 확인하려면 저장소 루트에서 `python3 -B -m unittest discover -s performance/business`를 실행한다. [테스트](tests/)는 임시 데이터로 AWS 전송용 파일 구성, 재고 정합성과 응답 시간 집계를 검사한다.

## 실행 전 확인

- macOS, Docker Desktop, JDK 25, Node.js와 npm, Python 3.9 이상, Chrome, OpenSSL, k6 1.4.2를 사용한다. Chrome 경로는 `CHROME_BIN`으로 지정할 수 있다.
- `ERP_ROOT` 아래에 `erp-auth`, `erp-item`, `erp-sales`, `erp-procurement`, `erp-inventory`, `erp-notification`, `erp-frontend` 저장소가 필요하다. [버전 목록](environment/versions)에 있는 커밋을 읽을 수 있어야 한다. 다른 저장소의 작업 트리는 바꾸지 않는다.
- `erp250` 프로젝트와 로컬 포트 18443, 18301, 18960이 비어 있어야 한다. 실행 디렉터리는 저장소 밖에 둔다. 생성된 암호와 인증서, DB 초기화 파일, Compose 파일을 공유하지 않는다.
- Docker의 PostgreSQL에 서비스별 DB를 만든다. 창고와 공급사는 각 서비스의 초기 데이터를 사용한다. 직원은 테스트 계정 250명만 등록한다. 업무용 부품 100종은 본사 창고에 각 1만 개, 동시성 검증용 100종은 각 10개로 시작한다.

## 준비와 실행

infra 저장소 루트에서 실행한다. 아래 예시의 첫 경로는 로컬 저장소 위치에 맞춘다.

```bash
export ERP_ROOT="$HOME/Coding/hyundai-autoever-4th-erp"
P="$PWD/performance/business"
D="$(mktemp -d)/session"
bash "$P/stage.sh" "$D"
bash "$P/setup.sh" "$D"
cd "$D"
python3 -m venv venv
venv/bin/pip install -r "$P/requirements.txt"
venv/bin/python "$P/scenarios/races.py"
cp "$P/scenarios/business.js" .
venv/bin/python "$P/run.py" --smoke
```

`races.py`는 동시 요청 9종을 각각 세 번 검증한다. 두 HTTP 요청 구간이 겹치지 않으면 새 부품으로 반복한다. 같은 발주나 주문에 성공 응답이 두 번 오더라도 재고 이동은 한 번이어야 한다. 주문 상태, 예약, 수량, 이동 이력 중 하나라도 예상과 다르면 중단한다. 결과는 `races.jsonl`에서 확인한다.

예비 실행은 k6 12명과 Chrome 5명을 사용한다. 주문번호 충돌을 포함해 업무 요청이 실패하면 k6가 0이 아닌 종료 코드를 반환한다. 실행별 `events.jsonl`에서 응답 코드, 요청 ID와 후속 주문 처리 여부를 확인하고 다음 단계로 진행한다. 같은 DB를 유지하면 예비 실행 기록이 남으므로 전후 비교 시 초기 수량과 주문 건수를 함께 기록한다.

```bash
bash "$P/launch.sh" "$D" "$P"
# 종료 코드와 관계없이 실행 결과가 저장됐는지 확인한다.
run=$(ls -dt run-* | head -1)
venv/bin/python "$P/analysis/report.py" "$run" > result.json
```

## 측정 범위

- 로그인한 브라우저 5명이 먼저 접속한다. k6 사용자는 0명에서 45명, 145명, 245명까지 증가한다. 마지막 로그인에 1초를 배정해 시작 540초부터 1140초 직전까지를 목표 구간으로 집계한다.
- 관리자는 주문 승인과 발주 확정, 집계 조회를 맡는다. 본사 직원은 발주·입고·출고와 재고 조회, 지점 직원은 부품 조회·주문·수령을 맡는다. 대기열로 번호를 넘기고 다음 담당자가 목록 검색과 상세 조회를 거쳐 처리한다. 한 업무가 끝나면 5~15초 기다린다.
- 브라우저 5개는 서로 다른 세션으로 부품 목록과 판매 요청 목록의 집계 카드를 연다. 화면 이동부터 응답 성공과 표·집계 값 표시 후 두 번의 렌더링 프레임까지 잰다. 조회 전용 브라우저와 k6 사용자의 역할을 구분한다.
- 액세스 토큰은 만료 60초 전부터 각 사용자가 갱신한다. SSE는 같은 토큰을 읽고 갱신을 직접 호출하지 않는다. 화면이 SSE를 열지 않는 프론트엔드 버전에 맞춰 보조 클라이언트가 계정당 한 연결을 유지한다. `ready`와 `changed`에서 알림 목록을 조회한다.
- 인증 인원은 액세스 토큰 만료 시각과 최근 35초 안의 활동을 약 1초 간격으로 확인한 추정치다. 401, 갱신 실패, 접속 인원 부족, SSE 재연결은 별도로 확인한다. API 분포는 k6 업무 요청만 포함한다. 제어 요청과 알림 조회까지 합친 k6 기본 수치를 업무 처리량으로 사용하지 않는다.
- `before.json`, `after.json`, `settled.json`은 시작 전, 종료 직후, 20초 후의 DB 기록이다. `resources.log`는 컨테이너 사용량과 PostgreSQL 잠금 대기 표본이다. HikariCP 대기는 수집하지 않는다.
- Grafana 화면은 `venv/bin/python "$P/metrics/grafana.py" 시작시각ms 종료시각ms dashboard.png`로 저장한다. 시각은 Unix 밀리초다. Gateway의 5분 이동 지표와 10분간의 클라이언트 분포는 집계 방식이 다르다.

## 주문번호 충돌 재현

본 실행의 `settled.json`과 결과를 저장한 뒤 실행 디렉터리에서 `venv/bin/python "$P/scenarios/number_race.py"`를 한 번 실행한다. 직원 두 명이 동시에 새 주문을 등록하는 과정을 판매와 구매에서 각각 다섯 번 반복한다. `number-race.jsonl`에서 요청 시간이 겹쳤는지와 각 요청의 HTTP 상태, 오류 코드, 요청 ID를 확인한다. 생성한 주문은 후속 처리하지 않으므로 본 실행의 정합성 집계에서 제외한다.

## 종료

결과를 따로 보관한 뒤 해당 실행 디렉터리에서 아래 명령으로 테스트 컨테이너만 정지한다. DB 볼륨은 유지한다. 재측정하려면 기존 결과를 보관하고 격리된 새 Docker 환경에서 시작한다.

```bash
docker stop erp250-grafana erp250-prom
docker compose -p erp250 -f compose.json stop
```

## 부품 검색 10만 건 실험

별도 로컬 테스트 DB에만 [items.sql](scenarios/items.sql)을 적용한다. 이 스크립트는 기존 테스트용 부품에 BENCH 품번 10만 건을 더한다. 로컬 테스트 HTTPS 서버가 준비되면 실행 디렉터리에 [items.js](scenarios/items.js)를 복사하고 `k6 run --summary-export=plain.json items.js`를 실행한다. ERP 계정 250명으로 로그인한 뒤 각자 3회 요청한다. 첫 요청은 1초에 걸쳐 분산한다. 1번 계정은 단가를 변경하고 나머지는 품번·이름 검색, 분류와 활성 필터, 501번째 페이지를 조회한다. HTTP 상태와 품번, 전체 건수, 단가를 함께 검사한다.

Item의 `db/search-indexes.sql`을 부품 DB에 적용한 뒤 Item을 재시작한다. 인덱스 유무는 기동 시 확인한다. 두 조건 모두 예열한 후 같은 스크립트로 비교한다. 연결 오류나 정지 계정이 포함된 회차는 별도 기록한다. 제조사·차종은 현재 목록 API의 검색 조건이 아니며 정렬은 SKU 오름차순이다.

250명 혼합 시험은 기본 목록을 호출한다. 이전에 보낸 `keyword=LT`는 서버가 무시하므로 제거했다. 혼합 시험 종료 후 [search.js](scenarios/search.js)를 `password`가 있는 실행 디렉터리로 복사해 실행하면 20명이 품번·한글 이름·결과 없음 조건으로 각각 100회씩 조회한다. 응답 건수와 품번도 함께 검사한다.
