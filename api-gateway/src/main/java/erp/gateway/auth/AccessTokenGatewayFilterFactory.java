package erp.gateway.auth;

import io.jsonwebtoken.Claims;
import io.jsonwebtoken.JwtException;
import io.jsonwebtoken.JwtParser;
import io.jsonwebtoken.Jwts;
import io.jsonwebtoken.security.Keys;
import java.nio.charset.StandardCharsets;
import java.util.Optional;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.cloud.gateway.filter.GatewayFilter;
import org.springframework.cloud.gateway.filter.factory.AbstractGatewayFilterFactory;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import reactor.core.publisher.Mono;

@Component
public class AccessTokenGatewayFilterFactory extends AbstractGatewayFilterFactory<Object> {
    private static final Logger log = LoggerFactory.getLogger(AccessTokenGatewayFilterFactory.class);
    public static final String AUTH_NS = AccessTokenGatewayFilterFactory.class.getName() + ".auth";
    static final String STREAM_SUBJECT = AccessTokenGatewayFilterFactory.class.getName() + ".streamSubject";
    private static final String PREFIX = "Bearer ";

    // #52 수정: 거부 응답을 401 하나에서 401·403·503 세 가지로 확장
    private static final Rejection UNAUTHORIZED = new Rejection(HttpStatus.UNAUTHORIZED,
            "UNAUTHORIZED", "유효한 액세스 토큰이 필요합니다.");
    // #52 추가: 정지된 사용자 (erp-auth ErrorCode.ACCOUNT_SUSPENDED와 같은 코드·메시지)
    private static final Rejection SUSPENDED = new Rejection(HttpStatus.FORBIDDEN,
            "ACCOUNT_SUSPENDED", "사용자 계정이 정지되었습니다.");
    // #52 추가: Redis 장애로 정지 여부를 확인할 수 없을 때 (fail-closed)
    private static final Rejection UNAVAILABLE = new Rejection(HttpStatus.SERVICE_UNAVAILABLE,
            "AUTH_UNAVAILABLE", "인증 상태를 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.");

    private final JwtParser parser;
    private final String algorithm;
    private final AccessBlocklist accessBlocklist; // #52 추가

    public AccessTokenGatewayFilterFactory(@Value("${JWT_SECRET}") String secret,
                                           AccessBlocklist accessBlocklist) { // #52 추가: 블록리스트 주입
        super(Object.class);
        var key = Keys.hmacShaKeyFor(secret.getBytes(StandardCharsets.UTF_8));
        algorithm = key.getAlgorithm().replace("HmacSHA", "HS");
        parser = Jwts.parser().verifyWith(key).require("tokenType", "ACCESS").build();
        this.accessBlocklist = accessBlocklist;
    }

    @Override
    public GatewayFilter apply(Object config) {
        return (exchange, chain) -> {
            long authStart = System.nanoTime();
            var headers = exchange.getRequest().getHeaders().get(HttpHeaders.AUTHORIZATION);
            // #52 수정: isValid()의 true/false 대신 검증된 Claims를 받아 사번(sub)을 꺼낸다
            Claims claims = headers != null && headers.size() == 1 ? verify(headers.getFirst()) : null;
            if (claims == null) {
                return reject(exchange, UNAUTHORIZED);
            }
            // #52 추가: 토큰을 받을 때 이미 정지 상태였던 경우 (Redis 조회 불필요)
            if ("SUSPENDED".equals(claims.get("userStatus", String.class))) {
                return reject(exchange, SUSPENDED);
            }
            // #52 추가: 토큰을 받은 뒤에 정지된 경우 → 매 요청 Redis 블록리스트 조회
            // onErrorResume은 Redis 조회에만 걸리도록 Optional로 판정을 먼저 끝내고,
            // 실제 라우팅(chain.filter)은 그 뒤 flatMap에서 실행한다.
            // (chain.filter 뒤에 두면 다운스트림 에러까지 503으로 바뀐다)
            return accessBlocklist.isBlocked(claims.getSubject())
                    .map(blocked -> blocked ? Optional.of(SUSPENDED) : Optional.<Rejection>empty())
                    .onErrorResume(e -> {
                        log.warn("블록리스트 조회 실패, 요청을 거부합니다: {}", e.toString());
                        return Mono.just(Optional.of(UNAVAILABLE));
                    })
                    .flatMap(rejection -> rejection
                            .map(r -> reject(exchange, r))
                            .orElseGet(() -> {
                                exchange.getAttributes().put(AUTH_NS, System.nanoTime() - authStart);
                                exchange.getAttributes().put(STREAM_SUBJECT, claims.getSubject());
                                return chain.filter(exchange);
                            }));
        };
    }

    // #52 수정: isValid() → verify(). 유효하면 Claims, 아니면 null (검증 조건은 기존과 동일)
    private Claims verify(String header) {
        if (!header.regionMatches(true, 0, PREFIX, 0, PREFIX.length())) {
            return null;
        }
        try {
            var jwt = parser.parseSignedClaims(header.substring(PREFIX.length()));
            var claims = jwt.getPayload();
            boolean valid = algorithm.equals(jwt.getHeader().getAlgorithm()) && claims.getExpiration() != null
                    && claims.getSubject() != null && !claims.getSubject().isBlank();
            return valid ? claims : null;
        } catch (JwtException | IllegalArgumentException ignored) {
            return null;
        }
    }

    // #52 추가: 거부 응답 작성 (기존 apply() 안의 401 응답 코드를 분리)
    private Mono<Void> reject(ServerWebExchange exchange, Rejection rejection) {
        var response = exchange.getResponse();
        response.setStatusCode(rejection.status());
        if (rejection.status() == HttpStatus.UNAUTHORIZED) {
            response.getHeaders().set(HttpHeaders.WWW_AUTHENTICATE, "Bearer");
        }
        response.getHeaders().setContentType(MediaType.APPLICATION_JSON);
        return response.writeWith(Mono.just(response.bufferFactory().wrap(rejection.body())));
    }

    // #52 추가: 상태 코드와 응답 본문 묶음 (형식은 erp-auth ApiResponse 에러와 동일)
    private record Rejection(HttpStatus status, byte[] body) {
        Rejection(HttpStatus status, String code, String message) {
            this(status, """
                    {"success":false,"data":null,"error":{"code":"%s","message":"%s"}}"""
                    .formatted(code, message).getBytes(StandardCharsets.UTF_8));
        }
    }
}
