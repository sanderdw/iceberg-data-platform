"""The portals' own pages, scripts, styles and fonts: public files, the same for everyone who asks."""

import gzip
import hashlib
import re
from functools import lru_cache
from mimetypes import guess_type

from fastapi.responses import FileResponse, Response

COMPRESSED = {".html", ".js", ".css", ".svg", ".ttf"}


@lru_cache(maxsize=128)
def _load(path, mtime_ns, size):
    """The digest of a file and its gzip form, made once per version of the file."""
    body = path.read_bytes()
    zipped = gzip.compress(body, 9, mtime=0) if path.suffix in COMPRESSED else body
    return hashlib.sha256(body).hexdigest()[:32], zipped if len(zipped) < len(body) else None


def _accepts_gzip(header):
    for item in header.lower().split(","):
        coding, _, weight = item.partition(";")
        if coding.strip() == "gzip":
            return not re.fullmatch(r"q=0(\.0*)?", weight.strip())
    return False


def static_response(request, path):
    """Answer with the file, or with 304 when the browser's copy is still current.

    Only for files without anything personal in them: a compressed answer that mixes a secret with a visitor's
    input leaks the secret through its length (BREACH). cache_control() lets browsers keep only these answers.
    """
    stat = path.stat()
    digest, zipped = _load(path, stat.st_mtime_ns, stat.st_size)
    # A range is a part of the plain file. Each form has its own ETag, so a browser never joins parts of both.
    use_gzip = (zipped is not None and "range" not in request.headers
                and _accepts_gzip(request.headers.get("accept-encoding", "")))
    etag = f'"{digest}-gzip"' if use_gzip else f'"{digest}"'
    headers = {"ETag": etag, **({"Vary": "Accept-Encoding"} if zipped is not None else {})}
    request.state.static_file = True
    known = request.headers.get("if-none-match", "")
    if known.strip() == "*" or etag in re.findall(r'"[^"]*"', known):
        return Response(status_code=304, headers=headers)
    if use_gzip:
        return Response(zipped, headers=headers | {"Content-Encoding": "gzip"}, media_type=guess_type(path)[0])
    return FileResponse(path, headers=headers)


def cache_control(request, response):
    """Browsers keep a static file but ask before each use, so a deploy never mixes versions. They keep nothing else."""
    static = getattr(request.state, "static_file", False) and response.status_code in (200, 206, 304)
    return "no-cache" if static else "no-store"
