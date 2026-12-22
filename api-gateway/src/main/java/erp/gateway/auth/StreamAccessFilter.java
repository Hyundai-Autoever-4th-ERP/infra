package erp.gateway.auth;

import java.time.Duration;
import org.reactivestreams.Publisher;
import org.springframework.core.io.buffer.DataBuffer;
import org.springframework.http.server.reactive.ServerHttpResponseDecorator;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import org.springframework.web.server.WebFilter;
import org.springframework.web.server.WebFilterChain;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

@Component
class StreamAccessFilter implements WebFilter {
    private final AccessBlocklist blocklist;

    StreamAccessFilter(AccessBlocklist blocklist) {
        this.blocklist = blocklist;
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, WebFilterChain chain) {
        String path = exchange.getRequest().getPath().value();
        if (!path.equals("/api/notifications/stream") && !path.equals("/api/v1/notifications/stream")) {
            return chain.filter(exchange);
        }
        // 이미 응답이 시작된 스트림은 상태 코드를 바꿀 수 없어 연결을 종료한다.
        var response = new ServerHttpResponseDecorator(exchange.getResponse()) {
            @Override
            public Mono<Void> writeAndFlushWith(Publisher<? extends Publisher<? extends DataBuffer>> body) {
                String employee = exchange.getAttribute(AccessTokenGatewayFilterFactory.STREAM_SUBJECT);
                if (employee == null) {
                    return super.writeAndFlushWith(body);
                }
                var close = Flux.interval(Duration.ofSeconds(20))
                        .concatMap(tick -> blocklist.isBlocked(employee))
                        .onErrorReturn(true)
                        .filter(Boolean::booleanValue);
                return super.writeAndFlushWith(Flux.from(body).takeUntilOther(close));
            }
        };
        return chain.filter(exchange.mutate().response(response).build());
    }
}
