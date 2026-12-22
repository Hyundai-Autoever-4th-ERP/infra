package erp.gateway.auth;

import io.micrometer.core.instrument.MeterRegistry;
import java.util.concurrent.atomic.AtomicInteger;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import reactor.core.publisher.Mono;

@Component
@EnableScheduling
@ConditionalOnProperty(name = "erp.redis.probe.enabled", havingValue = "true")
class BlocklistProbe {
    private final AccessBlocklist blocklist;
    private final AtomicInteger available;

    BlocklistProbe(AccessBlocklist blocklist, MeterRegistry registry) {
        this.blocklist = blocklist;
        this.available = registry.gauge("erp.blocklist.available", new AtomicInteger(0));
    }

    // Check the same ACL and command as a real request, independently of process liveness.
    @Scheduled(fixedDelayString = "${erp.redis.probe.interval:15s}")
    public Mono<Void> check() {
        return Mono.defer(() -> blocklist.isBlocked("infra-check"))
                .doOnNext(ignored -> available.set(1))
                .onErrorResume(error -> {
                    available.set(0);
                    return Mono.empty();
                })
                .then();
    }
}
