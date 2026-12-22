package erp.gateway.auth;

import java.time.Duration;
import org.junit.jupiter.api.Test;
import org.springframework.mock.http.server.reactive.MockServerHttpRequest;
import org.springframework.mock.web.server.MockServerWebExchange;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class StreamAccessFilterTest {
    @Test
    void closesBothPathsOnBlockOrRedisFailure() {
        AccessBlocklist blocklist = mock(AccessBlocklist.class);
        when(blocklist.isBlocked("A")).thenReturn(Mono.just(true));
        when(blocklist.isBlocked("B")).thenReturn(Mono.error(new IllegalStateException()));
        StreamAccessFilter filter = new StreamAccessFilter(blocklist);
        Mono.when(stream(filter, "/api/notifications/stream", "A"),
                  stream(filter, "/api/v1/notifications/stream", "B"))
                .block(Duration.ofSeconds(26));
        verify(blocklist).isBlocked("A");
        verify(blocklist).isBlocked("B");
    }

    private Mono<Void> stream(StreamAccessFilter filter, String path, String employee) {
        var exchange = MockServerWebExchange.from(MockServerHttpRequest.get(path));
        exchange.getAttributes().put(AccessTokenGatewayFilterFactory.STREAM_SUBJECT, employee);
        return filter.filter(exchange, next -> next.getResponse().writeAndFlushWith(Flux.never()));
    }
}
