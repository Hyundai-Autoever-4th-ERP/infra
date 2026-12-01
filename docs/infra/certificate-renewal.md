# 개발 서버를 다시 켰는데 인증서 갱신은 왜 기다릴까?

개발 EC2를 오래 꺼 두면 인증서 갱신을 확인할 시각도 지나간다. 그래서 서버를 켠 뒤 45초가 지나면 갱신 작업을 호출하고, 평소에는 자정과 정오에 다시 확인하도록 systemd 타이머를 설정했다.

그런데 45초는 **Certbot을 호출하는 시점**이다. 기존 명령인 `renew --quiet`에는 Certbot 자체의 무작위 대기가 남아 있었다. 타이머가 제때 실행돼도 갱신 확인은 뒤로 밀릴 수 있었다. 서버를 켜고 곧바로 HTTPS로 연동을 확인하는 개발 환경에서는 이 차이가 중요했다.

수정한 건 갱신 명령 한 줄이다.

```diff
-ExecStart=/usr/local/sbin/erp-certbot renew --quiet
+ExecStart=/usr/local/sbin/erp-certbot renew --quiet --no-random-sleep-on-renew
```

갱신할 때가 됐는지는 그대로 Certbot이 판단한다. 달라진 건 타이머가 깨운 뒤 바로 그 판단을 시작한다는 점이다. 명령이 성공하면 systemd가 NGINX를 reload해 갱신된 인증서를 읽을 수 있게 한다. [갱신 명령을 바꾼 커밋](https://github.com/Hyundai-Autoever-4th-ERP/infra/commit/6758f318c35c317223b90b4980890062afc94e8e)
