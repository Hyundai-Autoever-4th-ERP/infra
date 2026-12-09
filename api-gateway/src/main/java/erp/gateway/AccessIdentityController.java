package erp.gateway;

import org.springframework.http.CacheControl;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

@RestController
class AccessIdentityController {
    private final AccessIdentityVerifier verifier;

    AccessIdentityController(AccessIdentityVerifier verifier) {
        this.verifier = verifier;
    }

    @GetMapping("/internal/access-identity")
    ResponseEntity<AccessIdentity> identity(@RequestHeader HttpHeaders headers) {
        return verifier.verify(headers.get(HttpHeaders.AUTHORIZATION))
                .map(identity -> ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(identity))
                .orElseGet(() -> ResponseEntity.status(HttpStatus.UNAUTHORIZED).cacheControl(CacheControl.noStore())
                        .header(HttpHeaders.WWW_AUTHENTICATE, "Bearer").build());
    }
}
