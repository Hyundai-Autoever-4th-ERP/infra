# 개발 서버 배포

Jenkins가 [SSM 문서](bootstrap/ssm-dev.json)를 통해 EC2의 [deploy-service.sh](deploy-service.sh)를 실행한다. 서비스 이름과 이미지가 정해지면 디스크 여유 공간을 검사하고 새 버전을 올린다. [blue-green.py](blue-green.py)가 요청을 넘긴 뒤 [check-dev-api.sh](check-dev-api.sh)로 API를 호출하고 [slot_check.py](slot_check.py)로 응답한 슬롯을 확인한다.

| 작업 | 확인할 파일 |
| --- | --- |
| 배포가 중단됐을 때 | [이전 버전 복구 절차](https://github.com/Hyundai-Autoever-4th-ERP/infra/wiki/service-rollback) · [배포 회귀 테스트](../ci/deploy/) |
| 새 서버 초기 설정 | [Redis 준비, HTTPS 발급, 블루·그린 전환](bootstrap/) |
| 도메인별 연결 경로 확인 | [ERP와 Jenkins Nginx 설정](nginx/) · [Grafana Nginx 설정](../monitoring/nginx/) |
| 디스크가 부족할 때 | [EC2 이미지 점검](images/list-old-images.py) · [ECR 이미지 보관](images/ecr-retention.py) |
| 메모리와 DB 연결 수 비교 | [서버 상태 관찰](diagnostics/observe-dev.sh) · [DB 연결 풀 비교](diagnostics/compare-pools.py) |

## 서버에 설치할 파일 준비

배포 스크립트를 바꿀 때는 저장소 루트에서 다음 명령으로 [배포에 필요한 파일](stage.sh)을 한 곳에 모은다. 기존 디렉터리를 지정하면 덮어쓰지 않고 종료한다.

```sh
work=$(mktemp -d)
sh deploy/stage.sh "$work/erp"
ls "$work/erp"
```

생성한 파일 6개는 서버의 `/opt/erp`에 같은 이름으로 설치한다. 기존 설정과 배포 기록이 있으므로 디렉터리 전체를 교체하지 않는다. [개발 Compose](../compose.dev.yaml), [슬롯 설정](../compose.blue-green.yaml), [모니터링 배포 파일](../monitoring/README.md#배포-파일-준비)은 변경할 때 따로 준비한다. 초기 설정 스크립트와 이미지 정리 타이머도 매 배포마다 다시 설치할 필요가 없다.
