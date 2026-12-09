package erp.gateway;

import java.nio.charset.StandardCharsets;
import java.util.Set;
import org.springframework.http.HttpMethod;
import org.springframework.cloud.gateway.filter.GatewayFilter;
import org.springframework.cloud.gateway.filter.factory.AbstractGatewayFilterFactory;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import reactor.core.publisher.Mono;

@Component
public class AccessTokenGatewayFilterFactory extends AbstractGatewayFilterFactory<Object> {
    private static final byte[] UNAUTHORIZED = """
            {"success":false,"data":null,"error":{"code":"UNAUTHORIZED","message":"유효한 액세스 토큰이 필요합니다."}}
            """.strip().getBytes(StandardCharsets.UTF_8);

    private static final Set<String> WRITERS = Set.of("ADMIN", "HQ_MANAGER", "HQ_STAFF");
    private static final Set<String> EMPLOYEES = Set.of("ADMIN", "HQ_MANAGER", "HQ_STAFF", "BRANCH_MANAGER", "BRANCH_STAFF");
    private static final byte[] FORBIDDEN = """
            {"success":false,"data":null,"error":{"code":"FORBIDDEN","message":"요청 권한이 없습니다."}}
            """.strip().getBytes(StandardCharsets.UTF_8);
    private final AccessIdentityVerifier verifier;

    public AccessTokenGatewayFilterFactory(AccessIdentityVerifier verifier) {
        super(Object.class);
        this.verifier = verifier;
    }

    @Override
    public GatewayFilter apply(Object config) {
        return (exchange, chain) -> {
            var headers = exchange.getRequest().getHeaders().get(HttpHeaders.AUTHORIZATION);
            var identity = verifier.verify(headers);
            var request = exchange.getRequest();
            if (identity.isPresent() && permitted(request.getPath().value(), request.getMethod(), identity.get().role())) {
                return chain.filter(exchange);
            }
            var response = exchange.getResponse();
            var status = identity.isEmpty() ? HttpStatus.UNAUTHORIZED : HttpStatus.FORBIDDEN;
            response.setStatusCode(status);
            if (status == HttpStatus.UNAUTHORIZED) {
                response.getHeaders().set(HttpHeaders.WWW_AUTHENTICATE, "Bearer");
            }
            response.getHeaders().setContentType(MediaType.APPLICATION_JSON);
            return response.writeWith(Mono.just(response.bufferFactory().wrap(identity.isEmpty() ? UNAUTHORIZED : FORBIDDEN)));
        };
    }

    private boolean permitted(String path, HttpMethod method, String role) {
        if (path.equals("/api/v1/notifications") || path.startsWith("/api/v1/notifications/")) {
            if (path.equals("/api/v1/notifications/admin") || path.equals("/api/v1/notifications/admin/")) {
                return "ADMIN".equals(role);
            }
            return role != null && EMPLOYEES.contains(role);
        }
        if (path.equals("/api/v1/items") || path.startsWith("/api/v1/items/")) {
            return method == HttpMethod.GET || method == HttpMethod.HEAD || (role != null && WRITERS.contains(role));
        }
        return true;
    }
}
