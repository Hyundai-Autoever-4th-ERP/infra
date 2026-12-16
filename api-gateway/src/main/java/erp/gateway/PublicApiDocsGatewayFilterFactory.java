package erp.gateway;

import org.springframework.cloud.gateway.filter.GatewayFilter;
import org.springframework.cloud.gateway.filter.factory.AbstractGatewayFilterFactory;
import org.springframework.cloud.gateway.filter.factory.rewrite.ModifyResponseBodyGatewayFilterFactory;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import reactor.core.publisher.Mono;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ObjectNode;

// Item과 Notification의 내부 서비스 주소는 유지하고 통합 OpenAPI에 공개 경로만 표시한다.
@Component
public class PublicApiDocsGatewayFilterFactory extends AbstractGatewayFilterFactory<Object> {
    private final ModifyResponseBodyGatewayFilterFactory modifyResponse;
    private final JsonMapper mapper;

    public PublicApiDocsGatewayFilterFactory(ModifyResponseBodyGatewayFilterFactory modifyResponse, JsonMapper mapper) {
        super(Object.class);
        this.modifyResponse = modifyResponse;
        this.mapper = mapper;
    }

    @Override
    public GatewayFilter apply(Object config) {
        return modifyResponse.apply(new ModifyResponseBodyGatewayFilterFactory.Config()
                .setRewriteFunction(String.class, String.class, (exchange, body) -> {
                    var response = exchange.getResponse();
                    var type = response.getHeaders().getContentType();
                    if (body == null || body.isEmpty() || !response.getStatusCode().is2xxSuccessful()
                            || !MediaType.APPLICATION_JSON.isCompatibleWith(type)) {
                        return Mono.justOrEmpty(body);
                    }
                    var spec = mapper.readTree(body);
                    if (spec instanceof ObjectNode document && document.get("paths") instanceof ObjectNode paths) {
                        var published = mapper.createObjectNode();
                        paths.properties().forEach(entry -> {
                            String path = entry.getKey().replaceFirst("^/api/v1/(items|notifications)(?=/|$)", "/api/$1");
                            published.set(path, entry.getValue());
                        });
                        document.set("paths", published);
                    }
                    return Mono.just(mapper.writeValueAsString(spec));
                }));
    }
}
