# One login attempt from inside a compose client container.
# Prints: status<TAB>rate-limit-key<TAB>xff-seen-by-api

from __future__ import annotations

import sys
import urllib.error
import urllib.parse
import urllib.request


def main() -> None:
    url = sys.argv[1]
    username = sys.argv[2]
    forged = sys.argv[3] if len(sys.argv) > 3 else ""
    data = urllib.parse.urlencode({"username": username, "password": "nope"}).encode()
    headers = {"X-Forwarded-For": forged} if forged else {}
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status = response.status
            key = response.headers.get("X-Rate-Limit-Key", "")
            seen = response.headers.get("X-Seen-XFF", "")
    except urllib.error.HTTPError as exc:
        status = exc.code
        key = exc.headers.get("X-Rate-Limit-Key", "") if exc.headers else ""
        seen = exc.headers.get("X-Seen-XFF", "") if exc.headers else ""
    sys.stdout.write(f"{status}\t{key}\t{seen}\n")


if __name__ == "__main__":
    main()
