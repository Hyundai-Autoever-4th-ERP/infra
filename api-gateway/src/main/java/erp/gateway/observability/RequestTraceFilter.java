package erp.gateway.observability;

import erp.gateway.auth.AccessTokenGatewayFilterFactory;
import erp.gateway.routing.PublicApiPaths;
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
            String location = response.getHeaders().getFirst("Location");
            if (location != null) {
                String published = PublicApiPaths.location(path, location);
                if (!published.equals(location)) {
                    response.getHeaders().set("Location", published);
                }
            }
            Route route = traced.getAttribute(ServerWebExchangeUtils.GATEWAY_ROUTE_ATTR);
            String name = route == null ? "unmatched" : route.getId();
            int status = response.getStatusCode() == null ? 200 : response.getStatusCode().value();
            long elapsed = System.nanoTime() - start;
            // Route IDs are bounded. Never use the URL, employee number or request ID as a metric label.
            registry.timer("erp.gateway.response", "route", name, "status", Integer.toString(status))
                    .record(elapsed, TimeUnit.NANOSECONDS);
            Long dispatched = traced.getAttribute(DispatchTimingFilter.START);
            long auth = traced.getAttributeOrDefault(AccessTokenGatewayFilterFactory.AUTH_NS, 0L);
            if (dispatched != null) {
                // 응답 커밋까지만 측정한다. SSE 연결 유지 시간은 포함하지 않는다.
                if (auth > 0) {
                    stage(name, "authentication", auth);
                }
                stage(name, "routing", dispatched - start - auth);
                stage(name, "upstream", start + elapsed - dispatched);
            }
            log.info("requestId={} method={} route={} status={} durationMs={} authUs={} upstreamUs={}",
                    id, request.getMethod(), name, status, TimeUnit.NANOSECONDS.toMillis(elapsed),
                    auth / 1000, dispatched == null ? -1 : (start + elapsed - dispatched) / 1000);
            return Mono.empty();
        });
        return chain.filter(traced);
    }

    private void stage(String route, String phase, long nanos) {
        registry.timer("erp.gateway.stage", "route", route, "phase", phase)
                .record(nanos, TimeUnit.NANOSECONDS);
    }
}
