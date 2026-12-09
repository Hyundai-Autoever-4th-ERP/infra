package erp.gateway;

import io.jsonwebtoken.JwtException;
import io.jsonwebtoken.JwtParser;
import io.jsonwebtoken.Jwts;
import io.jsonwebtoken.security.Keys;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Optional;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
class AccessIdentityVerifier {
    private final JwtParser parser;
    private final String algorithm;

    AccessIdentityVerifier(@Value("${JWT_SECRET}") String secret) {
        var key = Keys.hmacShaKeyFor(secret.getBytes(StandardCharsets.UTF_8));
        algorithm = key.getAlgorithm().replace("HmacSHA", "HS");
        parser = Jwts.parser().verifyWith(key).require("tokenType", "ACCESS").build();
    }

    Optional<AccessIdentity> verify(List<String> headers) {
        if (headers == null || headers.size() != 1 || !headers.getFirst().regionMatches(true, 0, "Bearer ", 0, 7)) {
            return Optional.empty();
        }
        try {
            var jwt = parser.parseSignedClaims(headers.getFirst().substring(7));
            var claims = jwt.getPayload();
            if (!algorithm.equals(jwt.getHeader().getAlgorithm()) || claims.getExpiration() == null
                    || claims.getSubject() == null || claims.getSubject().isBlank()) {
                return Optional.empty();
            }
            return Optional.of(new AccessIdentity(claims.getSubject(), claims.get("role", String.class)));
        } catch (JwtException | IllegalArgumentException ignored) {
            return Optional.empty();
        }
    }
}
