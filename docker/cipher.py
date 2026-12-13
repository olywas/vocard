"""Install the upstream amd64 yt-cipher binary on the end user's machine.

The image does not redistribute yt-cipher. Pin the GHCR blob AND the executable.
The single verified executable is copied to /tmp, so /config can be noexec.
"""
from hashlib import sha256
from pathlib import Path
from urllib.request import Request, urlopen
import io
import json
import os
import tarfile
import tempfile
import time

# kikkia/yt-cipher 7f1b4df8720bbc36cc30117bef0abe2cf74b4403, Deno, linux/amd64
LAYER_SHA = "d9d739731628f64b78ae2313738c7ff0a1565e9371173e6a31e2fd9ba3f8ed58"
LAYER_BYTES = 37_829_195
BINARY_SHA = "2fcf740816bcaf1f4b4e1804341723ef52b45046addd66d76876e101241ef930"
BINARY_BYTES = 114_793_104
CACHE = Path("/config/cache/yt-server")
TARGET = Path("/tmp/yt-server")


def _download():
    with urlopen("https://ghcr.io/token?service=ghcr.io&scope=repository:kikkia/yt-cipher:pull",
                 timeout=15) as response:
        token = json.loads(response.read(65536))["token"]
    request = Request("https://ghcr.io/v2/kikkia/yt-cipher/blobs/sha256:" + LAYER_SHA)
    request.add_unredirected_header("Authorization", "Bearer " + token)
    with urlopen(request, timeout=60) as response:
        blob = response.read(LAYER_BYTES + 1)
    if len(blob) != LAYER_BYTES or sha256(blob).hexdigest() != LAYER_SHA:
        raise RuntimeError("CIPHER_LAYER_INVALID")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r|gz") as archive:
        for member in archive:
            if member.name == "app/server" and member.isfile() and member.size == BINARY_BYTES:
                return archive.extractfile(member).read(BINARY_BYTES + 1)
    raise RuntimeError("CIPHER_BINARY_MISSING")


def _write(path, data, mode):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.close()
            os.chmod(tmp.name, mode)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _valid(data):
    return len(data) == BINARY_BYTES and sha256(data).hexdigest() == BINARY_SHA


def install():
    data = b""
    if CACHE.is_file() and CACHE.stat().st_size == BINARY_BYTES:
        with CACHE.open("rb") as file:
            data = file.read(BINARY_BYTES + 1)
    if not _valid(data):
        for attempt in range(3):
            try:
                data = _download()
                break
            except (OSError, KeyError, ValueError, tarfile.TarError):
                if attempt == 2:
                    raise RuntimeError("CIPHER_DOWNLOAD_FAILED") from None
                time.sleep(2 ** attempt)
        if not _valid(data):
            raise RuntimeError("CIPHER_BINARY_INVALID")
        _write(CACHE, data, 0o600)
    _write(TARGET, data, 0o700)
    return str(TARGET)
