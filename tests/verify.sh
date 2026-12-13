#!/bin/sh
set -eu
image=${1:-vocard:latest}
cd "$(dirname "$0")/.."
docker run --network none --rm --entrypoint python -w /opt/bot \
    -e VOCARD_GUILD_ID=123456789012345679 -e CLIENT_ID=123456789012345678 \
    "$image" -m unittest discover -s tests -q
docker run --network none --rm --entrypoint python -w /opt/dashboard \
    -e PYTHONPATH=/opt/dashboard-deps "$image" -m unittest -q test_dashboard
docker run --network none --rm --entrypoint python -w /workspace \
    -v "$PWD:/workspace:ro" "$image" -m unittest discover -s tests -p 'test_*.py' -q

# Smoke test includes real startup and YouTube requests, no live Discord accounts.
sh tests/smoke.sh "$image"
