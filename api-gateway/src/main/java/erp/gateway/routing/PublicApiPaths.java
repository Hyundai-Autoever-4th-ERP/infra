package erp.gateway.routing;

import java.util.regex.Pattern;

// 통합 문서와 등록 응답에서 같은 경로만 공개 주소로 변환한다.
public final class PublicApiPaths {
    private static final Pattern VERSIONED = Pattern.compile(
            "^/api/v1/(items|notifications|vendors|purchase-orders|sales-orders)(?=/|$)");

    private PublicApiPaths() {}

    static String publish(String path) {
        return VERSIONED.matcher(path).replaceFirst("/api/$1");
    }

    public static String location(String requestPath, String location) {
        var match = VERSIONED.matcher(location);
        if (match.find()) {
            String root = "/api/" + match.group(1);
            if (requestPath.equals(root) || requestPath.startsWith(root + "/")) {
                return match.replaceFirst("/api/$1");
            }
        }
        return location;
    }
}
