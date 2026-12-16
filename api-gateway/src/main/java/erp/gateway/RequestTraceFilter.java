package erp.gateway;

import io.micrometer.core.instrument.MeterRegistry;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.cloud.gateway.route.Route;
import org.springframework.cloud.gateway.support.ServerWebExchangeUtils;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import org.springframework.web.server.WebFilter;
import org.springframework.web.server.WebFilterChain;
import reactor.core.publisher.Mono;

@Component
@Order(Ordered.HIGHEST_PRECEDENCE)
class RequestTraceFilter implements WebFilter {
    private static final Logger log = LoggerFactory.getLogger(RequestTraceFilter.class);
    private static final String REQUEST_ID = "X-Request-Id";
    private final MeterRegistry registry;

    RequestTraceFilter(MeterRegistry registry) {
        this.registry = registry;
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, WebFilterChain chain) {
        var request = exchange.getRequest();
        String path = request.getPath().value();
        if (!path.startsWith("/api/")) {
            return chain.filter(exchange);
        }
        String id = UUID.randomUUID().toString().replace("-", "");
        long start = System.nanoTime();
        var traced = exchange.mutate()
                .request(request.mutate().headers(headers -> headers.set(REQUEST_ID, id)).build())
                .build();
        var response = traced.getResponse();
        response.beforeCommit(() -> {
            response.getHeaders().set(REQUEST_ID, id);
            if (path.equals("/api/notifications/stream") || path.equals("/api/v1/notifications/stream")) {
                response.getHeaders().set("X-Accel-Buffering", "no");
            }
            // 부품 등록 응답의 Location도 호출자가 사용한 공개 경로를 따른다.
            if (path.equals("/api/items")) {
                String location = response.getHeaders().getFirst("Location");
                if (location != null) {
                    response.getHeaders().set("Location", location.replaceFirst("^/api/v1/items/", "/api/items/"));
                }
            }
            Route route = traced.getAttribute(ServerWebExchangeUtils.GATEWAY_ROUTE_ATTR);
            String name = route == null ? "unmatched" : route.getId();
            int status = response.getStatusCode() == null ? 200 : response.getStatusCode().value();
            long elapsed = System.nanoTime() - start;
            // Route IDs are bounded. Never use the URL, employee number or request ID as a metric label.
            registry.timer("erp.gateway.response", "route", name, "status", Integer.toString(status))
                    .record(elapsed, TimeUnit.NANOSECONDS);
            log.info("requestId={} method={} route={} status={} durationMs={}",
                    id, request.getMethod(), name, status, TimeUnit.NANOSECONDS.toMillis(elapsed));
            return Mono.empty();
        });
        return chain.filter(traced);
    }
}
