"""One slot header on the final HTTP response, shared by public deployment checks."""
import re
import sys
from typing import NamedTuple
from urllib.parse import urlsplit


class Observation(NamedTuple):
    actual: str
    count: int
    request_id: str

    def matches(self, expected):
        return expected in ("blue", "green") and self.actual == expected

    def describe(self, method, url, header, expected):
        # Keep query strings, cookies, and untrusted header values out of deployment logs.
        target = expected if expected in ("blue", "green") else "invalid"
        return (f"method={method} path={urlsplit(url).path} header={header} expected={target} "
                f"actual={self.actual} count={self.count} requestId={self.request_id}")


def inspect_slot(headers, header):
    # curl can include a proxy handshake or a 100 Continue before the final response.
    final = headers.replace("\r\n", "\n").rstrip("\n").rsplit("\n\n", 1)[-1]
    fields = {header.lower(): [], "x-request-id": []}
    previous = None
    for line in final.split("\n"):
        if line.startswith((" ", "\t")):
            if previous in fields:
                fields[previous][-1] = ""  # Reject folded values.
            continue
        name, separator, value = line.partition(":")
        previous = name.lower() if separator else None
        if previous in fields:
            fields[previous].append(value.strip(" \t"))

    values = fields[header.lower()]
    if not values:
        actual = "missing"
    elif len(values) > 1:
        actual = "duplicate"
    else:
        actual = values[0] if values[0] in ("blue", "green") else "invalid"
    ids = fields["x-request-id"]
    request_id = ids[0] if len(ids) == 1 and re.fullmatch("[0-9a-f]{32}", ids[0]) else "-"
    return Observation(actual, len(values), request_id)


if __name__ == "__main__":
    header, expected, method, url, status = sys.argv[1:]
    observation = inspect_slot(sys.stdin.buffer.read().decode("latin1"), header)
    if status != "200" or not observation.matches(expected):
        detail = observation.describe(method, url, header, expected)
        print(f"Slot check failed: {detail} returned {status}", file=sys.stderr)
        sys.exit(1)
