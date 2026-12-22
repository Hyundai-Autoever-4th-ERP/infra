package erp.gateway;

import com.sun.net.httpserver.HttpServer;
import erp.gateway.routing.PublicApiPaths;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import io.jsonwebtoken.Jwts;
import javax.crypto.SecretKey;
import java.time.Duration;
import java.time.Instant;
import java.util.Base64;
import java.util.Date;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.data.redis.RedisConnectionFailureException;
import org.springframework.data.redis.core.ReactiveStringRedisTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import reactor.core.publisher.Mono;
import tools.jackson.databind.json.JsonMapper;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.when;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        properties = "management.endpoints.web.exposure.include=health,prometheus")
class DomainRouteTest {
    private static final String TEST_SECRET = Base64.getEncoder().encodeToString(Jwts.SIG.HS256.key().build().getEncoded());
    private static final SecretKey SIGNING_KEY = io.jsonwebtoken.security.Keys.hmacShaKeyFor(TEST_SECRET.getBytes(StandardCharsets.UTF_8));
    private static final List<HttpServer> upstreams = new ArrayList<>();
    private static final AtomicInteger upstreamCalls = new AtomicInteger();

    // #52 추가: 테스트에는 실제 Redis가 없으므로 Mock으로 대체한다
    // (Dockerfile 빌드 안의 check 단계에도 Redis가 없다)
    @org.springframework.beans.factory.annotation.Autowired
    io.micrometer.core.instrument.MeterRegistry meters;

    @MockitoBean
    ReactiveStringRedisTemplate redis;

    // #52 추가: 기본은 "차단 안 됨". 각 테스트에서 필요할 때만 덮어쓴다
    @BeforeEach
    void notBlockedByDefault() {
        when(redis.hasKey(anyString())).thenReturn(Mono.just(false));
    }

    @DynamicPropertySource
    static void configureServices(DynamicPropertyRegistry properties) throws IOException {
        properties.add("JWT_SECRET", () -> TEST_SECRET);
        for (String domain : List.of("auth", "item", "inventory", "procurement", "sales", "notification")) {
            HttpServer upstream = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            upstream.createContext("/", exchange -> {
                upstreamCalls.incrementAndGet();
                String requestId = exchange.getRequestHeaders().getFirst("X-Request-Id");
                if (requestId != null) {
                    exchange.getResponseHeaders().set("X-Observed-Id", requestId);
                    exchange.getResponseHeaders().set("X-Request-Id", requestId);
                }
                String path = exchange.getRequestURI().getPath();
                if (path.startsWith("/api/v1/") && exchange.getRequestMethod().equals("POST")) {
                    exchange.getResponseHeaders().set("Location", path.replaceFirst("/drafts$", "") + "/A%2BB");
                }
                String result = domain + " " + exchange.getRequestURI();
                String resource = switch (domain) {
                    case "item", "notification" -> domain + "s";
                    case "procurement" -> "vendors";
                    case "sales" -> "sales-orders";
                    default -> null;
                };
                if (path.equals("/v3/api-docs") && resource != null) {
                    exchange.getResponseHeaders().set("Content-Type", "application/json");
                    result = """
                            {"openapi":"3.0.1","paths":{
                              "/api/v1/%1$s":{"get":{"summary":"목록","security":[{"bearerAuth":[]}]}},
                              "/api/v1/%1$s/{id}":{"patch":{}},
                              "/api/v1/%1$s-extra":{},
                              %2$s
                              "/internal/notifications/events":{"post":{}}
                            }}
                            """.formatted(resource, domain.equals("procurement")
                            ? "\"/api/v1/purchase-orders/{id}/receive\":{\"post\":{}},"
                            : "");
                }
                byte[] body = result.getBytes(StandardCharsets.UTF_8);
                exchange.sendResponseHeaders(200, body.length);
                try (var output = exchange.getResponseBody()) {
                    output.write(body);
                }
            });
            upstream.start();
            upstreams.add(upstream);
            properties.add(domain.toUpperCase(java.util.Locale.ROOT) + "_SERVICE_URL",
                    () -> "http://127.0.0.1:" + upstream.getAddress().getPort());
        }
    }

    @Test
    void exportsResponseBucketsByRouteAndStatus(@LocalServerPort int port) throws Exception {
        var response = callVendors(port, accessToken("B001", "ACTIVE"));
        assertEquals(200, response.statusCode());
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + "/actuator/prometheus"))
                .timeout(Duration.ofSeconds(5)).GET().build();
        var scrape = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
        assertEquals(200, scrape.statusCode());

        var samples = scrape.body().lines()
                .filter(line -> line.startsWith("erp_gateway_response_seconds_"))
                .filter(line -> line.contains("route=\"procurement\"") && line.contains("status=\"200\""))
                .toList();
        assertTrue(samples.stream().anyMatch(line -> line.startsWith("erp_gateway_response_seconds_count{")));
        assertTrue(samples.stream().anyMatch(line -> line.startsWith("erp_gateway_response_seconds_sum{")));
        var buckets = samples.stream().filter(line -> line.startsWith("erp_gateway_response_seconds_bucket{")).toList();
        var limits = List.of("0.005", "0.01", "0.025", "0.05", "0.1", "0.25", "0.5", "1.0", "2.5", "5.0", "10.0", "+Inf");
        assertEquals(limits.size(), buckets.size(), buckets::toString);
        for (String limit : limits) {
            assertTrue(buckets.stream().anyMatch(line -> line.contains("le=\"" + limit + "\"")), buckets::toString);
        }
    }

    @ParameterizedTest
    @ValueSource(strings = {"/api/notifications/stream", "/api/v1/notifications/stream"})
    void correlatesRequestsWithoutTrustingCallerIds(String path, @LocalServerPort int port) throws Exception {
        var client = HttpClient.newHttpClient();
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                .header("X-Request-Id", "from-browser").GET();
        var denied = client.send(request.build(), HttpResponse.BodyHandlers.ofString());
        assertEquals(401, denied.statusCode());
        String deniedId = denied.headers().firstValue("X-Request-Id").orElseThrow();
        assertTrue(deniedId.matches("[a-f0-9]{32}"));
        var result = client.send(request.header("Authorization", "Bearer " + accessToken("B001", "ACTIVE"))
                .build(), HttpResponse.BodyHandlers.ofString());
        assertEquals(200, result.statusCode());
        String forwardedId = result.headers().firstValue("X-Observed-Id").orElseThrow();
        assertTrue(forwardedId.matches("[a-f0-9]{32}") && !forwardedId.equals(deniedId));
        assertEquals(List.of(forwardedId), result.headers().allValues("X-Request-Id"));
        assertEquals("no", result.headers().firstValue("X-Accel-Buffering").orElseThrow());
        assertEquals("notification /api/v1/notifications/stream", result.body());
    }

    @ParameterizedTest
    @ValueSource(strings = {"auth", "inventory"})
    void servesDomainSpec(String domain, @LocalServerPort int port) throws Exception {
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + "/docs/" + domain)).GET().build();
        var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
        assertEquals(200, response.statusCode());
        assertEquals(domain + " /v3/api-docs", response.body());
    }

    @ParameterizedTest
    @CsvSource({"item,items", "notification,notifications", "procurement,vendors", "sales,sales-orders"})
    void publishesOnlyUnversionedPathsForSwagger(String domain, String resource, @LocalServerPort int port) throws Exception {
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + "/docs/" + domain)).GET().build();
        var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
        assertEquals(200, response.statusCode());
        var paths = JsonMapper.builder().build().readTree(response.body()).get("paths");
        String path = "/api/" + resource;
        if (domain.equals("procurement")) {
            assertTrue(paths.get("/api/purchase-orders/{id}/receive").has("post"));
            assertEquals(5, paths.size());
        } else {
            assertEquals(4, paths.size());
        }
        assertEquals("목록", paths.get(path).at("/get/summary").asString());
        assertTrue(paths.get(path).at("/get/security/0").has("bearerAuth"));
        assertTrue(paths.get(path + "/{id}").has("patch"));
        assertTrue(paths.has("/api/v1/" + resource + "-extra"));
        assertTrue(paths.get("/internal/notifications/events").has("post"));
    }

    @ParameterizedTest
    @CsvSource({"GET,/api/items?skus=A%2BB&size=1,item", "PUT,/api/items/A%2BB/unit-conversions,item",
            "GET,/api/vendors?keyword=A%2BB&size=1,procurement", "GET,/api/purchase-orders,procurement",
            "POST,/api/purchase-orders/PO-001/receive,procurement", "GET,/api/sales-orders,sales",
            "POST,/api/sales-orders/SO-001/approve,sales",
            "GET,/api/notifications/admin,notification", "PATCH,/api/notifications/1/read,notification"})
    void forwardsNewPathsAfterAuthentication(String method, String path, String domain,
                                            @LocalServerPort int port) throws Exception {
        var client = HttpClient.newHttpClient();
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                .method(method, HttpRequest.BodyPublishers.noBody());
        assertEquals(401, client.send(request.build(), HttpResponse.BodyHandlers.ofString()).statusCode());
        var result = client.send(request.header("Authorization", "Bearer " + accessToken("A001", "ACTIVE"))
                .build(), HttpResponse.BodyHandlers.ofString());
        assertEquals(200, result.statusCode());
        assertEquals(domain + " " + path.replaceFirst("^/api/", "/api/v1/"), result.body());
        for (String phase : List.of("authentication", "routing", "upstream")) {
            assertTrue(meters.get("erp.gateway.stage").tag("phase", phase).timer().count() > 0);
        }
        when(redis.hasKey("blocked:A001")).thenReturn(Mono.just(true));
        assertEquals(403, client.send(request.build(), HttpResponse.BodyHandlers.ofString()).statusCode());
    }

    @ParameterizedTest
    @ValueSource(strings = {"/api/items", "/api/v1/items", "/api/vendors", "/api/v1/vendors",
            "/api/purchase-orders", "/api/v1/purchase-orders", "/api/sales-orders", "/api/v1/sales-orders",
            "/api/sales-orders/drafts", "/api/v1/sales-orders/drafts"})
    void returnsLocationInTheRequestedFormat(String path, @LocalServerPort int port) throws Exception {
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                .header("Authorization", "Bearer " + accessToken("A001", "ACTIVE"))
                .POST(HttpRequest.BodyPublishers.noBody()).build();
        var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
        assertEquals(path.replaceFirst("/drafts$", "") + "/A%2BB", response.headers().firstValue("Location").orElseThrow());
    }

    @Test
    void leavesUnrelatedLocationsUnchanged() {
        for (String location : List.of("/api/v1/vendors-extra/1", "/api/v1/items/1", "https://other.example/api/v1/vendors/1")) {
            assertEquals(location, PublicApiPaths.location("/api/vendors", location));
        }
    }

    @ParameterizedTest
    @ValueSource(strings = {"/api/auth/login", "/api/auth/refresh", "/api/v1/vendors", "/api/v1/purchase-orders",
            "/api/inventory/stocks", "/api/v1/sales-orders", "/api/v1/items",
            "/api/v1/locations/1", "/api/v1/notifications", "/api/items", "/api/notifications"})
    void requiresLoginForProtectedRoutes(String path, @LocalServerPort int port) throws Exception {
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path)).GET().build();
        var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
        assertEquals(401, response.statusCode());
    }

    @ParameterizedTest
    @CsvSource({"ACCESS,true,60,200", "ACCESS,false,60,401", "ACCESS,true,-60,401", "REFRESH,true,60,401"})
    void checksProcurementToken(String type, boolean trustedIssuer, int lifetime, int expectedStatus,
                                @LocalServerPort int port) throws Exception {
        SecretKey key = trustedIssuer ? SIGNING_KEY : Jwts.SIG.HS256.key().build();
        String token = Jwts.builder().subject("test-user").claim("tokenType", type)
                .expiration(Date.from(Instant.now().plusSeconds(lifetime))).signWith(key).compact();
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + "/api/v1/vendors"))
                .header("Authorization", "Bearer " + token).GET().build();
        var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
        assertEquals(expectedStatus, response.statusCode());
    }

    @ParameterizedTest
    @CsvSource({
        "inventory,/api/inventory/stocks?page=1,60,200", "inventory,/api/inventory/stocks?page=1,-60,401",
        "sales,/api/v1/sales-orders,60,200", "sales,/api/v1/sales-orders/1,-60,401"
    })
    void checksAccessTokenExpiry(String domain, String path, int lifetime, int expectedStatus,
                                          @LocalServerPort int port) throws Exception {
        String token = Jwts.builder().subject("test-user").claim("tokenType", "ACCESS")
                .expiration(Date.from(Instant.now().plusSeconds(lifetime))).signWith(SIGNING_KEY).compact();
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                .header("Authorization", "Bearer " + token).GET().build();
        var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());

        assertEquals(expectedStatus, response.statusCode());
        if (expectedStatus == 200) {
            assertEquals(domain + " " + path, response.body());
        } else {
            assertEquals("Bearer", response.headers().firstValue("WWW-Authenticate").orElseThrow());
        }
    }

    @ParameterizedTest
    @ValueSource(strings = {"/api/auth/login", "/api/auth/refresh"})
    void forwardsPublicAuthRequestsWithoutAccessToken(String path, @LocalServerPort int port) throws Exception {
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                .POST(HttpRequest.BodyPublishers.noBody()).build();
        var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
        assertEquals(200, response.statusCode());
        assertEquals("auth " + path, response.body());
    }

    @ParameterizedTest
    @CsvSource({"GET,/api/users/me,auth", "GET,/api/users,auth", "PATCH,/api/users/me/password,auth",
            "POST,/api/auth/logout,auth", "GET,/api/v1/items,item", "GET,/api/v1/notifications,notification",
            "PATCH,/api/v1/notifications/1/read,notification"})
    void forwardsOnlyVerifiedAccessTokens(String method, String path, String domain,
                                          @LocalServerPort int port) throws Exception {
        var client = HttpClient.newHttpClient();
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                .method(method, HttpRequest.BodyPublishers.noBody());
        assertEquals(401, client.send(request.build(), HttpResponse.BodyHandlers.ofString()).statusCode());
        String token = Jwts.builder().subject("caller").claim("tokenType", "ACCESS")
                .expiration(Date.from(Instant.now().plusSeconds(60))).signWith(SIGNING_KEY).compact();
        var response = client.send(request.header("Authorization", "Bearer " + token).build(),
                HttpResponse.BodyHandlers.ofString());
        assertEquals(200, response.statusCode());
        assertEquals(domain + " " + path, response.body());
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void doesNotRouteInternalNotificationEvents(boolean authenticated, @LocalServerPort int port) throws Exception {
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + "/internal/notifications/events"))
                .POST(HttpRequest.BodyPublishers.noBody());
        if (authenticated) {
            String token = Jwts.builder().subject("erp-procurement").claim("tokenType", "ACCESS")
                    .claim("role", "NOTIFICATION_PUBLISHER")
                    .expiration(Date.from(Instant.now().plusSeconds(60))).signWith(SIGNING_KEY).compact();
            request.header("Authorization", "Bearer " + token);
        }
        var response = HttpClient.newHttpClient().send(request.build(), HttpResponse.BodyHandlers.ofString());
        assertEquals(404, response.statusCode());
    }

    @AfterAll
    static void stopServices() {
        upstreams.forEach(upstream -> upstream.stop(0));
    }

    @ParameterizedTest
    @CsvSource({
        "auth,/health/auth", "item,/health/item", "inventory,/health/inventory",
        "procurement,/health/procurement", "sales,/health/sales", "notification,/health/notification"
    })
    void forwardsToExpectedService(String domain, String path, @LocalServerPort int port) throws Exception {
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path)).GET().build();
        var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
        assertEquals(200, response.statusCode());
        assertEquals(domain + " " + (path.startsWith("/health/") ? "/actuator/health" : path), response.body());
    }

    // #52 추가: 토큰을 받은 뒤 정지된 사용자(블록리스트에 있음)는 403
    @Test
    void rejectsUserOnBlocklist(@LocalServerPort int port) throws Exception {
        when(redis.hasKey("blocked:B001")).thenReturn(Mono.just(true));
        var response = callVendors(port, accessToken("B001", "ACTIVE"));
        assertEquals(403, response.statusCode());
        assertTrue(response.body().contains("ACCOUNT_SUSPENDED"));
    }

    // #52 추가: 정지 상태로 발급된 토큰은 Redis 조회 없이 403
    @Test
    void rejectsTokenIssuedWhileSuspended(@LocalServerPort int port) throws Exception {
        var response = callVendors(port, accessToken("S001", "SUSPENDED"));
        assertEquals(403, response.statusCode());
    }

    // #52 추가: 블록리스트에 없는 사용자는 통과
    @Test
    void passesUserNotOnBlocklist(@LocalServerPort int port) throws Exception {
        var response = callVendors(port, accessToken("A001", "ACTIVE"));
        assertEquals(200, response.statusCode());
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void failsClosedWhenRedisIsDown(boolean blocked, @LocalServerPort int port) throws Exception {
        assertUnavailableWithoutForwarding(port, blocked, Mono.error(new RedisConnectionFailureException("down")));
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void failsClosedWhenRedisTimesOut(boolean blocked, @LocalServerPort int port) throws Exception {
        assertUnavailableWithoutForwarding(port, blocked, Mono.never());
    }

    private void assertUnavailableWithoutForwarding(int port, boolean blocked, Mono<Boolean> failure) throws Exception {
        String token = accessToken("A001", "ACTIVE");
        when(redis.hasKey("blocked:A001")).thenReturn(Mono.just(blocked)).thenReturn(failure);
        assertEquals(blocked ? 403 : 200, callVendors(port, token).statusCode());

        int before = upstreamCalls.get();
        var response = callVendors(port, token);
        assertEquals(503, response.statusCode());
        assertTrue(response.body().contains("AUTH_UNAVAILABLE"));
        assertEquals(before, upstreamCalls.get());
    }

    // #52 추가: 테스트용 액세스 토큰 생성
    private static String accessToken(String subject, String userStatus) {
        return Jwts.builder().subject(subject).claim("tokenType", "ACCESS").claim("userStatus", userStatus)
                .expiration(Date.from(Instant.now().plusSeconds(60))).signWith(SIGNING_KEY).compact();
    }

    // #52 추가: 보호 경로(/api/v1/vendors) 호출
    private static HttpResponse<String> callVendors(int port, String token) throws Exception {
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + "/api/v1/vendors"))
                .timeout(Duration.ofSeconds(5))
                .header("Authorization", "Bearer " + token).GET().build();
        return HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
    }
}
