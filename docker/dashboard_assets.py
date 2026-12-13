"""Fetch only the static browser files at image build time. No npm scripts run."""
import base64
import hashlib
import io
import tarfile
import time
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.request import urlopen


# npm package, version, dist.integrity (SHA-512), browser assets and notices.
PACKAGES = (
    ("chart.js", "4.6.3",
     "KbF9XJ3USE/eqhh5yNJh5fNIu/yDtVabYaNk2SueG86wpmN4XPAp+EAiOsTMQWdvnhUEDfvqd3RJuM37cWEKXg==",
     ["LICENSE.md", "dist/chart.umd.min.js"]),
    ("@fontsource-variable/roboto", "5.3.1",
     "EwmnbMFAw4WSkTuo6P2UFdOxW5EEN/A2dVMWy1w22/NXbH2yo0opHgaN95lbdKYoGsWBv11LbTesm8oX42DijQ==",
     ["LICENSE", "wght.css", "wght-italic.css", "files/*-wght-*.woff2"]),
    ("material-symbols", "0.51.0",
     "zGDrLDNIZchjZVDHelmwJlqDLQgHH4Pff7h448fiBxJwSFvsVk7fmCJlREVNYlXKYH10FKvNDd0uH7ES+cCzHg==",
     ["LICENSE", "outlined.css", "material-symbols-outlined.woff2"]),
    ("@fortawesome/fontawesome-free", "6.7.2",
     "JUOtgFW6k9u4Y+xeIaEiLr3+cjoUPiAuLXoyKOJSia6Duzb7pq+A76P9ZdPDoAoxHdHzq6gE9/jKBGXlZT8FbA==",
     ["LICENSE.txt", "css/all.min.css", "webfonts/*.woff2", "webfonts/*.ttf"]),
    ("jquery", "3.7.1",
     "m4avr8yL8kmFN8psrbFFFmB/If14iN5o9nw/NgnnM+kybDJpRsAynV2BsfpTYrTRysYUdADVD7CkUUizgkpLfg==",
     ["LICENSE.txt", "dist/jquery.min.js"]),
    ("sortablejs", "1.15.7",
     "Kk8wLQPlS+yi1ZEf48a4+fzHa4yxjC30M/Sr2AnQu+f/MPwvvX9XjZ6OWejiz8crBsLwSq8GHqaxaET7u6ux0A==",
     ["LICENSE", "Sortable.min.js"]),
    ("jquery-sortablejs", "1.0.1",
     "tKSyPMC+VfepxfFngVDmOJeYEGakzGHYh+/FgqzqHYJa29cN8i6LN0xlCI8Oc0ShTBWqra+zOgQmlydAVaeWkg==",
     ["package.json", "jquery-sortable.js"]),
    ("colorthief", "2.4.0",
     "0U48RGNRo5fVO+yusBwgp+d3augWSorXabnqXUu9SabEhCpCgZJEUjUTTI41OOBBYuMMxawa3177POT6qLfLeQ==",
     ["LICENSE", "dist/color-thief.min.js"]),
)


def download(name, version, digest):
    basename = name.split("/")[-1]
    url = f"https://registry.npmjs.org/{name}/-/{basename}-{version}.tgz"
    for attempt in range(3):
        try:
            with urlopen(url, timeout=30) as response:
                data = response.read(24 * 1024 * 1024)
            break
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    if hashlib.sha512(data).digest() != base64.b64decode(digest, validate=True):
        raise ValueError(f"DASHBOARD_ASSET_INTEGRITY_FAILED {name}@{version}")
    return data


def prepare(root):
    for name, version, digest, patterns in PACKAGES:
        target = root / name.split("/")[-1]
        data = download(name, version, digest)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for pattern in patterns:
                matches = [item for item in archive if item.isfile()
                           and fnmatchcase(item.name, "package/" + pattern)]
                if not matches:
                    raise ValueError(f"DASHBOARD_ASSET_MISSING {name}@{version} {pattern}")
                for item in matches:
                    output = target / item.name.removeprefix("package/")
                    if not output.resolve().is_relative_to(target.resolve()):
                        raise ValueError("DASHBOARD_ASSET_PATH_INVALID")
                    output.parent.mkdir(parents=True, exist_ok=True)
                    content = archive.extractfile(item).read()
                    if name == "@fontsource-variable/roboto" and output.suffix == ".css":
                        content = content.replace(b"Roboto Variable", b"Roboto")
                    output.write_bytes(content)


if __name__ == "__main__":
    prepare(Path("static/vendor"))
