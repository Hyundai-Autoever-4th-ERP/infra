package erp.gateway;

import io.jsonwebtoken.JwtException;
import io.jsonwebtoken.JwtParser;
import io.jsonwebtoken.Jwts;
import io.jsonwebtoken.security.Keys;
import java.nio.charset.StandardCharsets;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.cloud.gateway.filter.GatewayFilter;
import org.springframework.cloud.gateway.filter.factory.AbstractGatewayFilterFactory;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import reactor.core.publisher.Mono;

@Component
public class ProcurementAccessTokenGatewayFilterFactory extends AbstractGatewayFilterFactory<Object> {
    private static final String PREFIX = "Bearer ";
    private static final byte[] UNAUTHORIZED = """
            {"success":false,"data":null,"error":{"code":"UNAUTHORIZED","message":"유효한 액세스 토큰이 필요합니다."}}
            """.strip().getBytes(StandardCharsets.UTF_8);

    private final JwtParser parser;
    private final String algorithm;

    public ProcurementAccessTokenGatewayFilterFactory(@Value("${JWT_SECRET}") String secret) {
        super(Object.class);
        var key = Keys.hmacShaKeyFor(secret.getBytes(StandardCharsets.UTF_8));
        algorithm = key.getAlgorithm().replace("HmacSHA", "HS");
        parser = Jwts.parser().verifyWith(key).require("tokenType", "ACCESS").build();
    }

    @Override
    public GatewayFilter apply(Object config) {
        return (exchange, chain) -> {
            var headers = exchange.getRequest().getHeaders().get(HttpHeaders.AUTHORIZATION);
            if (headers != null && headers.size() == 1 && isValid(headers.getFirst())) {
                return chain.filter(exchange);
            }
            var response = exchange.getResponse();
            response.setStatusCode(HttpStatus.UNAUTHORIZED);
            response.getHeaders().set(HttpHeaders.WWW_AUTHENTICATE, "Bearer");
            response.getHeaders().setContentType(MediaType.APPLICATION_JSON);
            return response.writeWith(Mono.just(response.bufferFactory().wrap(UNAUTHORIZED)));
        };
    }

    private boolean isValid(String header) {
        if (!header.regionMatches(true, 0, PREFIX, 0, PREFIX.length())) {
            return false;
        }
        try {
            var jwt = parser.parseSignedClaims(header.substring(PREFIX.length()));
            var claims = jwt.getPayload();
            return algorithm.equals(jwt.getHeader().getAlgorithm()) && claims.getExpiration() != null
                    && claims.getSubject() != null && !claims.getSubject().isBlank();
        } catch (JwtException | IllegalArgumentException ignored) {
            return false;
        }
    }
}
