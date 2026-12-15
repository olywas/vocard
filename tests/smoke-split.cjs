// Run with: node tests/smoke-split.cjs vocard-dm163:rc
const assert = require("node:assert/strict")
const {execFileSync, spawnSync} = require("node:child_process")
const {randomUUID} = require("node:crypto")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const {setTimeout: delay} = require("node:timers/promises")

const image = process.argv[2]
assert.ok(image && /^[a-z\d][a-z\d./:_-]*$/i.test(image), "Pass a locally built Vocard image")
const context = process.platform === "win32" ? "desktop-linux" : "default"
const endpoint = execFileSync("docker", ["context", "inspect", context, "--format", "{{.Endpoints.docker.Host}}"],
    {encoding: "utf8", timeout: 15_000}).trim()
assert.match(endpoint, /^(npipe|unix):\/\//, "The smoke test requires a local Docker daemon")

const root = path.resolve(__dirname, "..")
const project = "vocard-smoke-split-" + randomUUID()
const audio = "vocard-audio"
const web = "vocard-web"
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "vocard-smoke-split-"))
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

function configure() {
    run("image", "inspect", image, "--format", "{{.Id}}")
    const example = path.join(root, "deploy/docker/compose.truenas.split.yaml")
    const model = JSON.parse(run(...composeArgs, "--file", example, "config", "--format", "json"))
    const credentials = {VOCARD_CLIENT_ID: "123456789012345678", VOCARD_GUILD_ID: "123456789012345679",
        VOCARD_DOMAIN: "radio.example.org"}
    const services = {}
    const volumes = {"test-config": {}}
    for (const role of [web, audio]) {
        const source = model.services[role]
        const shared = source.volumes.filter(volume => volume.type === "volume")
        const mounts = shared.map(({source, target, read_only}) => {
            volumes[source] = {}
            return {type: "volume", source, target, read_only}
        })
        services[role] = {
            image,
            pull_policy: "never",
            restart: "no",
            user: source.user,
            cpu_shares: source.cpu_shares,
            stop_grace_period: source.stop_grace_period,
            environment: {...credentials, VOCARD_ROLE: source.environment.VOCARD_ROLE},
            volumes: mounts,
        }
    }
    services[web].environment.VOCARD_CLIENT_SECRET = "fixture-local-example"
    services[web].volumes.push(fixture("src/dashboard/main.py", "/opt/dashboard/original.py"),
        fixture("tests/fake-provider.py", "/opt/dashboard/main.py"))
    services[audio].environment.VOCARD_TOKEN = "fixture-no-discord"
    services[audio].volumes.push("test-config:/config", fixture("src/bot/main.py", "/opt/bot/original.py"),
        fixture("tests/check-room.py", "/opt/bot/main.py"))
    services.probe = {
        image,
        pull_policy: "never",
        user: "568:568",
        entrypoint: ["python", "/opt/bot/room-probe.py"],
        environment: {PYTHONPATH: "/opt/bot-deps"},
        volumes: [fixture("tests/check-room.py", "/opt/bot/room-probe.py")],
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

function probe(phase) {
    console.log(compose("run", "--rm", "--no-deps", "-T", "probe", phase))
}

async function smoke() {
    let upAttempted = false
    try {
        fs.writeFileSync(envFile, "")
        configure()
        console.log(`Starting the isolated Compose project ${project} with ${image}`)
        upAttempted = true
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
        probe("before")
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
        probe("after")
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
