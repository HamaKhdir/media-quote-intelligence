"""URL canonicalisation.

The same article reaches us under several URLs (RSS adds tracking parameters,
BBC serves the same story on bbc.com and bbc.co.uk, fragments, trailing
slashes...). De-duplication only works on one canonical form.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Query parameters that never change the content of a page.
TRACKING_PARAMS = frozenset(
    {"fbclid", "gclid", "mc_cid", "mc_eid", "ocid", "ref", "cmpid", "s_cid", "taid"}
)
TRACKING_PREFIXES = ("utm_", "at_")

# Hosts that serve identical content: map to one preferred host.
HOST_ALIASES = {
    "bbc.com": "www.bbc.co.uk",
    "www.bbc.com": "www.bbc.co.uk",
    "bbc.co.uk": "www.bbc.co.uk",
    "m.bbc.co.uk": "www.bbc.co.uk",
}


def _is_tracking(key: str) -> bool:
    k = key.lower()
    return k in TRACKING_PARAMS or k.startswith(TRACKING_PREFIXES)


def canonicalize(url: str) -> str:
    """Return a stable canonical form of an article URL.

    - scheme forced to https, host lower-cased and de-aliased
    - tracking parameters removed, remaining parameters sorted
    - fragment removed, trailing slash removed (except for the root path)
    """
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    host = HOST_ALIASES.get(host, host)
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query = urlencode(
        sorted(
            (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _is_tracking(k)
        )
    )
    return urlunsplit(("https", host, path, query, ""))
