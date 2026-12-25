"""The portals' own pages, scripts, styles and fonts: public files, the same for everyone who asks."""

import gzip
import hashlib
import re
from functools import lru_cache
from mimetypes import guess_type

from fastapi.responses import FileResponse, Response

COMPRESSED = {".html", ".js", ".css", ".svg", ".ttf"}
IMMUTABLE = "max-age=31536000, immutable"


@lru_cache(maxsize=128)
def _pack(body, compress):
    """The digest and the gzip form of some content, made once."""
    zipped = gzip.compress(body, 9, mtime=0) if compress else body
    return hashlib.sha256(body).hexdigest()[:32], zipped if len(zipped) < len(body) else None


@lru_cache(maxsize=128)
def _load(path, mtime_ns, size):
    return _pack(path.read_bytes(), path.suffix in COMPRESSED)


def _file(path):
    """A file's digest and gzip form, made again only when the file changes."""
    stat = path.stat()
    return _load(path, stat.st_mtime_ns, stat.st_size)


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
    digest, zipped = _file(path)
    # Only the address with this content's own digest may skip the check: during a deploy an older server can be asked
    # for a newer version.
    cache = IMMUTABLE if request.query_params.get("v") == digest else "no-cache"
    return _respond(request, digest, zipped, cache, guess_type(path)[0], lambda headers: FileResponse(path, headers=headers))


def page_response(request, path, find):
    """Answer with an HTML page whose scripts and styles carry their version, so a browser asks for each version once.

    find gives the file behind an address. Fonts keep their plain address: the design system names them too, and the
    browser would load each one twice.
    """
    def versioned(match):
        return f'{match[1]}?v={_file(find(match[2]))[0]}"'

    body = re.sub(r'((?:src|href)="/([^"?]+\.(?:js|css)))"', versioned, path.read_text(encoding="utf-8")).encode()
    return _respond(request, *_pack(body, True), "no-cache", "text/html",
                    lambda headers: Response(body, headers=headers, media_type="text/html"))


def _respond(request, digest, zipped, cache, media_type, plain):
    # A range is a part of the plain file. Each form has its own ETag, so a browser never joins parts of both.
    use_gzip = (zipped is not None and "range" not in request.headers
                and _accepts_gzip(request.headers.get("accept-encoding", "")))
    etag = f'"{digest}-gzip"' if use_gzip else f'"{digest}"'
    headers = {"ETag": etag, **({"Vary": "Accept-Encoding"} if zipped is not None else {})}
    request.state.static_cache = cache
    known = request.headers.get("if-none-match", "")
    if known.strip() == "*" or etag in re.findall(r'"[^"]*"', known):
        return Response(status_code=304, headers=headers)
    if use_gzip:
        return Response(zipped, headers=headers | {"Content-Encoding": "gzip"}, media_type=media_type)
    return plain(headers)


def cache_control(request, response):
    """Browsers may keep static files: a versioned one for good, any other after asking each time, so a deploy never
    mixes versions. They keep nothing else."""
    return getattr(request.state, "static_cache", "no-store") if response.status_code in (200, 206, 304) else "no-store"
