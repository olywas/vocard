#!/bin/sh
# Real services, external searches, fake Discord, no external listener on the host.
set -eu
image=${1:-vocard:latest}
volume=$(docker volume create)
name="vocard-test-$volume"
cd "$(dirname "$0")/.."
cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker volume rm "$volume" >/dev/null
}
trap cleanup EXIT
trap 'exit 1' INT TERM
docker run --name "$name" -d \
    -v "$volume:/config" \
    -v "$PWD/src/bot/main.py:/opt/bot/original.py:ro" \
    -v "$PWD/tests/check-room.py:/opt/bot/main.py:ro" \
    -v "$PWD/src/dashboard/main.py:/opt/dashboard/original.py:ro" \
    -v "$PWD/tests/fake-provider.py:/opt/dashboard/main.py:ro" \
    -e VOCARD_DOMAIN=radio.example.org -e VOCARD_GUILD_ID=123456789012345679 \
    -e VOCARD_CLIENT_ID=123456789012345678 -e VOCARD_TOKEN=fixture-no-discord \
    -e VOCARD_CLIENT_SECRET=fixture-local-example \
    "$image" >/dev/null
for attempt in $(seq 1 120); do
    if docker logs "$name" 2>&1 | grep -q 'OK: 2 sessions'; then
        docker exec "$name" python run.py health
        docker exec "$name" python -c '
from pathlib import Path
import urllib.request as req
import zipfile, io
ports = {int(r[1].split(":")[1],16) for f in ("tcp","tcp6")
         for row in Path("/proc/net", f).read_text().splitlines()[1:]
         if (r := row.split())[3] == "0A" and set(r[1].split(":")[0]) == {"0"}}
assert ports == {8080}, ports
with req.urlopen("http://127.0.0.1:8080/source.zip", timeout=10) as r:
    files = set(zipfile.ZipFile(io.BytesIO(r.read())).namelist())
    assert {"src/dashboard/LICENSE","src/dashboard/main.py","docker/run.py","Dockerfile"} <= files
    assert not any(".env" in p or "settings.json" in p or "probe.py" in p for p in files)'
        echo "OK: two sessions, shared queue, only port 8080, health, sources"
        docker stop -t 45 "$name" >/dev/null
        test "$(docker inspect -f '{{.State.ExitCode}}' "$name")" = 0
        exit 0
    fi
    if [ "$(docker inspect -f '{{.State.Running}}' "$name")" != true ]; then break; fi
    sleep 2
done
echo "TEST_ROOM_FAILED: no successful queue test" >&2
docker logs "$name" 2>&1 | tail -n 25 >&2
exit 1
