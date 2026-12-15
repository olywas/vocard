// Run with: node tests/smoke-split.cjs IMAGE [--legacy]
const assert = require("node:assert/strict")
const {execFileSync, spawnSync} = require("node:child_process")
const {randomUUID} = require("node:crypto")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const {setTimeout: delay} = require("node:timers/promises")

const [image, layout, ...extra] = process.argv.slice(2)
assert.ok(image && /^[a-z\d][a-z\d./:_-]*$/i.test(image), "Pass a locally built Vocard image")
assert.ok(!extra.length && (layout === undefined || layout === "--legacy"), "Use IMAGE [--legacy]")
const legacy = layout === "--legacy"
const context = process.platform === "win32" ? "desktop-linux" : "default"
const endpoint = execFileSync("docker", ["context", "inspect", context, "--format", "{{.Endpoints.docker.Host}}"],
    {encoding: "utf8", timeout: 15_000}).trim()
assert.match(endpoint, /^(npipe|unix):\/\//, "The smoke test requires a local Docker daemon")

const root = path.resolve(__dirname, "..")
const project = "vocard-smoke-split-" + randomUUID()
const audio = "vocard-audio"
const web = "vocard-web"
const legacyShared = {
    "vocard-link": "/run/vocard-link",
    "vocard-audio-report": "/tmp/vocard-audio",
    "vocard-jvm-report": "/tmp/vocard-jvm",
}
const jvmPauseMs = 31.625
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "vocard-smoke-split-"))
// Linux uses the same two host binds as TrueNAS. Docker Desktop needs a
// Linux volume for POSIX ownership. Never use a path from the deployment file.
const seed = !legacy && process.platform === "linux" ? path.join(tmp, "fixture") : null
const envFile = path.join(tmp, "empty.env")
const testFile = path.join(tmp, "compose.json")
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^COMPOSE_/i.test(key)))
const docker = (...args) => ["--context", context, ...args]
const options = {encoding: "utf8", env, cwd: root, timeout: 90_000}
const run = (...args) => execFileSync("docker", docker(...args), options).trim()
const composeArgs = ["compose", "--env-file", envFile, "--project-directory", tmp, "--project-name", project]
const definition = ["--file", testFile]
let interrupted = false
process.on("SIGINT", () => { interrupted = true })
process.on("SIGTERM", () => { interrupted = true })
const compose = (...args) => run(...composeArgs, ...definition, ...args)
const attempt = (...args) => spawnSync("docker", docker(...composeArgs, ...definition, ...args), options)

function fixture(source, target) {
    return {type: "bind", source: path.join(root, source), target, read_only: true, bind: {create_host_path: false}}
}

function validateCompactMounts(services) {
    const audioMounts = services[audio].volumes
    const webMounts = services[web].volumes
    assert.equal(audioMounts.length, 1, "Compact audio must mount a single directory")
    assert.equal(webMounts.length, 1, "Compact web must mount a single directory")
    const [audioMount] = audioMounts
    const [webMount] = webMounts
    assert.equal(audioMount.type, "bind")
    assert.equal(webMount.type, "bind")
    assert.equal(audioMount.target, "/config")
    assert.equal(webMount.target, "/config")
    assert.ok(!audioMount.read_only, "Audio needs write access to /config")
    assert.equal(webMount.read_only, true, "Web must have a read-only mount")
    assert.equal(webMount.source, `${audioMount.source}/web`, "Web must only see the audio exchange directory")
    assert.equal(services[audio].environment.VOCARD_ROLE, "audio-compact")
    assert.equal(services[web].environment.VOCARD_ROLE, "web-compact")
}

function configure() {
    run("image", "inspect", image, "--format", "{{.Id}}")
    const example = path.join(root, "deploy/docker/compose.truenas.split.yaml")
    const model = JSON.parse(run(...composeArgs, "--file", example, "config", "--format", "json"))
    const credentials = {VOCARD_CLIENT_ID: "123456789012345678", VOCARD_GUILD_ID: "123456789012345679",
        VOCARD_DOMAIN: "radio.example.org"}
    if (!legacy) validateCompactMounts(model.services)
    const services = {}
    const volumes = seed ? {} : {"test-config": {}}
    if (seed) {
        // Only UID 568 in the fixture needs write access inside our private 0700 temp directory.
        fs.mkdirSync(seed)
        fs.chmodSync(seed, 0o733)
    }
    for (const role of [web, audio]) {
        const source = model.services[role]
        const mounts = []
        if (legacy) {
            for (const [name, target] of Object.entries(legacyShared)) {
                volumes[name] = {}
                mounts.push({type: "volume", source: name, target, read_only: role === web})
            }
        } else if (seed) {
            mounts.push({...source.volumes[0], source: path.join(seed, "data", role === web ? "web" : "")})
        } else if (role === web) {
            mounts.push({type: "volume", source: "test-config", target: "/config", read_only: true,
                volume: {subpath: "web", nocopy: true}})
        }
        services[role] = {
            image,
            pull_policy: "never",
            restart: "no",
            user: source.user,
            cpu_shares: source.cpu_shares,
            stop_grace_period: source.stop_grace_period,
            environment: {...credentials, VOCARD_ROLE: legacy ? role.slice("vocard-".length) : source.environment.VOCARD_ROLE},
            volumes: mounts,
        }
    }
    services[web].environment.VOCARD_CLIENT_SECRET = "fixture-local-example"
    services[web].volumes.push(fixture("src/dashboard/main.py", "/opt/dashboard/original.py"),
        fixture("tests/fake-provider.py", "/opt/dashboard/main.py"))
    services[audio].environment.VOCARD_TOKEN = "fixture-no-discord"
    if (!seed) services[audio].volumes.push("test-config:/config")
    services[audio].volumes.push(fixture("src/bot/main.py", "/opt/bot/original.py"),
        fixture("tests/check-room.py", "/opt/bot/main.py"))
    services["prepare-config"] = {
        image,
        pull_policy: "never",
        entrypoint: ["python", "-c", `
from pathlib import Path
import sys

config = Path(sys.argv[2])
config.mkdir(mode=0o700, exist_ok=True)
(config / 'vocard.env').touch(mode=0o600)
if sys.argv[1] == 'compact':
    (config / 'web').mkdir(mode=0o700)
`, legacy ? "legacy" : "compact", seed ? "/fixture/data" : "/config"],
        volumes: [seed ? {type: "bind", source: seed, target: "/fixture"} : "test-config:/config"],
    }
    services.probe = {
        image,
        pull_policy: "never",
        user: "568:568",
        working_dir: "/opt/bot",
        entrypoint: ["python", "-c", `
import asyncio
import json
import sys

import room_probe

check_audio_reports = room_probe.check_audio_reports

async def check_reports(client, expected_event):
    await check_audio_reports(client, expected_event)
    manager = await room_probe.session_headers(client, 'test-manager')
    endpoint = room_probe.BASE + '/api/audio-report'
    expected_time = sys.argv[2]
    for suffix in ('', '/download'):
        async with client.get(endpoint + suffix, headers=manager, allow_redirects=False) as response:
            assert response.status == 200, response.status
            if suffix:
                events = [json.loads(line) for line in (await response.text()).splitlines()]
            else:
                events = (await response.json())['events']
            assert any(row['event'] == 'AUDIO_JVM_PAUSE' and row.get('stage') == 'gc'
                       and row.get('pause_ms') == ${jvmPauseMs} and row['time'] == expected_time
                       for row in events), suffix or 'overview'

room_probe.check_audio_reports = check_reports
asyncio.run(room_probe.run_split_probe(sys.argv[1]))
print('OK: JVM pause decoded by dashboard overview and download')
`],
        environment: {PYTHONPATH: "/opt/bot-deps"},
        volumes: [fixture("tests/check-room.py", "/opt/bot/room_probe.py")],
    }
    fs.writeFileSync(testFile, JSON.stringify({services, volumes}))
}

async function waitFor(description, check, timeout) {
    const deadline = Date.now() + timeout
    while (Date.now() < deadline) {
        if (interrupted) throw new Error("Interrupted")
        if (check()) return
        await delay(800)
    }
    throw new Error(description + " timed out")
}

function healthy(service) {
    return attempt("exec", "-T", service, "python", "run.py", "health").status === 0
}

function requireRunning(service) {
    assert.ok(compose("ps", "-q", "--status", "running", service), `${service} exited`)
}

async function waitForWeb() {
    await waitFor("Web IPC readiness", () => {
        requireRunning(web)
        return attempt("exec", "-T", web, "python", "-c",
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/internal/ready', timeout=2).close()"
        ).status === 0
    }, 60_000)
    assert.ok(healthy(web), "Web healthcheck failed")
}

function audioIdentity() {
    const container = compose("ps", "-q", audio)
    const identity = run("inspect", "--format", "{{.Id}} {{.State.StartedAt}} {{.RestartCount}}", container)
    const source = `
from pathlib import Path
import json

def children(pid):
    return Path(f"/proc/{pid}/task/{pid}/children").read_text().split()

def identify(pid):
    stat = Path(f"/proc/{pid}/stat").read_text()
    name, fields = stat.split(" (", 1)[1].rsplit(") ", 1)
    return name, [pid, fields.split()[19]]

supervisor, = children("1")
processes = dict(identify(pid) for pid in children(supervisor))
assert sorted(processes) == ["java", "mongod", "python", "yt-server"], processes
print(json.dumps({"supervisor": identify(supervisor), "children": processes}))
`
    const processes = JSON.parse(compose("exec", "-T", audio, "python", "-c", source))
    return {identity, ...processes}
}

function checkStorage() {
    const source = `
from datetime import datetime, timezone
from errno import EROFS
from pathlib import Path
import json
import re
import stat
import sys
import time

role, layout = sys.argv[1:]
config = Path('/config')
if layout == 'legacy':
    exchange, reports, jvm = (Path(path) for path in ${JSON.stringify(Object.values(legacyShared))})
else:
    exchange = config / 'web' if role == 'audio' else config
    reports = exchange / 'audio'
    jvm = exchange / 'jvm'

def owned(path, mode):
    info = path.stat()
    assert (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (568, 568, mode), path

for path in (exchange, reports, jvm):
    assert path.is_dir(), path
    owned(path, 0o700)

link = exchange / 'web.json'
assert link.is_file()
owned(link, 0o600)
keys = json.loads(link.read_text())
assert set(keys) == {'ipc', 'session'}
assert all(re.fullmatch('[a-f0-9]{64}', value) for value in keys.values())
assert (jvm / 'pauses.log').stat().st_size > 0, 'Lavalink did not write the JVM log'
assert json.loads((jvm / 'live.json').read_text())['schema'] == 1, 'JVM telemetry not visible'

private = [config / name for name in ('db', '.runtime-secrets.json', '.runtime.lock', 'cache', 'vocard.env')]
if role == 'audio':
    assert (config / 'db' / 'WiredTiger').is_file(), 'MongoDB has no private state'
    assert all(path.exists() for path in private), 'Missing private audio data'
    owned(config / '.runtime-secrets.json', 0o600)
    if layout == 'compact':
        # Simulate inherited write access on a live HotSpot log after rotation.
        log = jvm / 'pauses.log'
        log.chmod(0o770)
        for _ in range(60):
            if stat.S_IMODE(log.stat().st_mode) in (0o600, 0o700):
                break
            time.sleep(0.1)
        else:
            raise AssertionError('The exporter did not secure the active JVM log')
        owned(jvm / 'live.json', 0o600)
    # Add a deterministic valid pause to the rotated file without touching the live Java writer.
    now = datetime.now(timezone.utc)
    stamp = now.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]
    with (jvm / 'pauses.log.0').open('x') as history:
        history.write(f'[{stamp}+0000][gc       ] GC(42) Pause Full (Smoke test) 32M->16M(64M) ${jvmPauseMs}ms\\n')
    print(now.isoformat(timespec='milliseconds'))
else:
    assert all(not path.exists() for path in private), 'Web can see private audio data'
    if layout == 'compact':
        assert {path.name for path in exchange.iterdir()} == {'web.json', 'audio', 'jvm'}
    for path in (exchange, reports, jvm):
        try:
            (path / '.smoke-write').touch(exist_ok=False)
        except OSError as error:
            assert error.errno == EROFS, (path, error.errno)
        else:
            raise AssertionError(f'Web has write access to {path}')
`
    const mode = legacy ? "legacy" : "compact"
    const pauseAt = compose("exec", "-T", audio, "python", "-c", source, "audio", mode)
    compose("exec", "-T", web, "python", "-c", source, "web", mode)
    console.log("OK: web can read the exchange paths but cannot write or access private audio data")
    return pauseAt
}

function probe(phase, pauseAt) {
    console.log(compose("run", "--rm", "--no-deps", "-T", "probe", phase, pauseAt))
}

async function smoke() {
    let upAttempted = false
    try {
        fs.writeFileSync(envFile, "")
        configure()
        console.log(`Starting the isolated ${legacy ? "legacy" : "compact"} Compose project ${project} with ${image}`)
        upAttempted = true
        compose("run", "--rm", "--no-deps", "-T", "prepare-config")
        compose("up", "-d", "--pull", "never", web, audio)
        await waitFor("Audio fixture on the real Lavalink node", () => {
            requireRunning(audio)
            requireRunning(web)
            return attempt("logs", "--no-color", audio).stdout?.includes("OK: split audio fixture ready")
        }, 480_000)
        assert.ok(healthy(audio), "Audio healthcheck failed")
        await waitForWeb()
        for (const service of [web, audio]) {
            const id = compose("ps", "-q", service)
            const ports = JSON.parse(run("inspect", "--format", "{{json .HostConfig.PortBindings}}", id))
            assert.deepEqual(ports ?? {}, {}, `${service} has a published host port`)
        }
        const pauseAt = checkStorage()
        probe("before", pauseAt)
        const before = audioIdentity()
        const webId = compose("ps", "-q", web)
        const webStartedAt = run("inspect", "--format", "{{.State.StartedAt}}", webId)
        console.log("Stopping only web and checking the audio process tree during the outage")
        compose("stop", web)
        assert.equal(compose("ps", "-q", "--status", "running", web), "")
        assert.equal(run("inspect", "--format", "{{.State.ExitCode}}", webId), "0")
        assert.ok(healthy(audio), "Audio healthcheck depended on web")
        assert.deepEqual(audioIdentity(), before)
        compose("start", web)
        await waitForWeb()
        assert.notEqual(run("inspect", "--format", "{{.State.StartedAt}}", webId), webStartedAt)
        probe("after", pauseAt)
        assert.deepEqual(audioIdentity(), before)
        console.log("OK: web-only restart preserved the audio container, supervisor, MongoDB, Lavalink, cipher and bot")
        console.log(JSON.stringify({ audio: before, restartedWeb: webId }))
    } catch (error) {
        if (upAttempted) {
            const logs = attempt("logs", "--no-color", "--tail", "35", web, audio)
            console.error(logs.stdout || logs.stderr)
        }
        throw error
    } finally {
        try {
            if (upAttempted) {
                compose("down", "--volumes")
                const label = "label=com.docker.compose.project=" + project
                for (const resource of [["ps", "--all"], ["network", "ls"], ["volume", "ls"]]) {
                    assert.equal(run(...resource, "--filter", label, "-q"), "", `Resources remain in ${project}`)
                }
            }
        } finally {
            if (seed && fs.existsSync(seed)) {
                if (fs.existsSync(path.join(seed, "data"))) {
                    // Only expose the new per-run fixture directory to the UID that wrote it.
                    run("run", "--rm", "--network", "none", "--entrypoint", "python",
                        "--mount", "type=bind,source=" + seed + ",target=/fixture", image,
                        "-c", "import shutil; shutil.rmtree('/fixture/data')")
                }
                fs.rmdirSync(seed)
            }
            if (fs.existsSync(testFile)) fs.unlinkSync(testFile)
            if (fs.existsSync(envFile)) fs.unlinkSync(envFile)
            fs.rmdirSync(tmp)
        }
    }
}

smoke().catch(error => {
    console.error(`SMOKE_SPLIT_FAILED: ${error.message}`)
    if (error.stdout) console.error(error.stdout.toString().trim())
    process.exitCode = 1
})
