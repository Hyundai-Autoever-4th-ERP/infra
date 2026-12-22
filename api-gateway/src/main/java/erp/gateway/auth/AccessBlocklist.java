package erp.gateway.auth;

import java.time.Duration;
import org.springframework.data.redis.core.ReactiveStringRedisTemplate;
import org.springframework.stereotype.Component;
import reactor.core.publisher.Mono;

// #52 추가: 정지 사용자 블록리스트 조회 (읽기 전용)
// erp-auth가 계정 정지 시 Redis에 쓰고, 게이트웨이는 매 요청 읽기만 한다.
@Component
public class AccessBlocklist {
    // erp-auth AccessBlocklistStore와 같은 키 규약. 바꿀 때는 두 저장소를 함께 바꾼다.
    private static final String KEY_PREFIX = "blocked:";
    private static final Duration TIMEOUT = Duration.ofSeconds(1);

    private final ReactiveStringRedisTemplate redis;

    public AccessBlocklist(ReactiveStringRedisTemplate redis) {
        this.redis = redis;
    }

    public Mono<Boolean> isBlocked(String employeeNumber) {
        return redis.hasKey(KEY_PREFIX + employeeNumber)
                .single()            // 응답이 비어 있으면 에러로 처리 → fail-closed
                .timeout(TIMEOUT);   // Redis가 멈춰도 요청이 계속 매달리지 않게
    }
}
