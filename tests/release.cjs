const assert = require("node:assert/strict")
const fs = require("node:fs")
const {execFileSync} = require("node:child_process")

const required = ["VOCARD_DOMAIN","VOCARD_GUILD_ID","VOCARD_CLIENT_ID","VOCARD_CLIENT_SECRET","VOCARD_TOKEN"]
const spotify = ["SPOTIFY_CLIENT_ID","SPOTIFY_CLIENT_SECRET"]
const template = fs.readFileSync("deploy/docker/vocard.env.example", "utf8")
const assignments = template.split(/\r?\n/).filter(line => line && !line.startsWith("#"))
assert.deepEqual(assignments, [...required, ...spotify, "VOCARD_RADIO_URLS"].map(name => name + "="),
    "The public configuration example must contain empty fields only")

const file = "compose.truenas.latest.yaml"
const splitFile = "compose.truenas.split.yaml"
assert.deepEqual(fs.readdirSync("deploy/docker").filter(name => /\.ya?ml$/i.test(name)).sort(), [file, splitFile],
    "Ship the stable and split TrueNAS Compose examples")
const path = "deploy/docker/" + file
const yaml = fs.readFileSync(path, "utf8")
assert.ok(yaml.trim().split("\n").length <= 23, "Keep the TrueNAS example short")
assert.doesNotMatch(yaml, /\b(?:build|include|privileged|env_file):|docker\.sock|\$\{/)
const result = JSON.parse(execFileSync("docker", ["compose","-p","vocard-test","-f",path,"config","--format","json"]))
assert.deepEqual(Object.keys(result.services), ["vocard-web"])
const app = result.services["vocard-web"]
assert.equal(app.user, "568:568", "Run Vocard as UID and GID 568 in TrueNAS")
assert.match(app.image, /^ghcr\.io\/[a-z\d_.-]+\/[a-z\d_.-]+:latest$/)
assert.equal(app.pull_policy,"always")
assert.equal(app.restart,"unless-stopped")
assert.deepEqual(app.volumes.map(vol => vol.target), ["/config"])
assert.deepEqual(app.environment, Object.fromEntries([...required, ...spotify].map(name => [name, ""])),
    "Keep the Discord and optional Spotify fields empty in the TrueNAS example")
assert.equal(app.network_mode, undefined)
assert.deepEqual(Object.keys(result.networks), ["default"])
assert.ok(!result.networks.default.external)
assert.deepEqual(app.ports.map(port => [port.host_ip, Number(port.published), port.target, port.protocol]),
    [["192.168.1.50", 47825, 8080, "tcp"]])
const splitPath = "deploy/docker/" + splitFile
const splitYaml = fs.readFileSync(splitPath, "utf8")
assert.doesNotMatch(splitYaml, /\b(?:build|include|privileged|env_file):|docker\.sock|\$\{|#|\n[ \t]*\r?\n/)
assert.match(splitYaml, /^services:\r?\n/, "Start the TrueNAS form with the services")
assert.equal(splitYaml.trimEnd().split(/\r?\n/).length, 35)
assert.match(splitYaml, /^services:\r?\n  vocard-audio:/)
assert.doesNotMatch(splitYaml, /<<:|[&*{}\[\]]/, "Use explicit fields without YAML anchors, aliases or inline collections")
const serviceBlocks = splitYaml.trimEnd().split(/^  vocard-(?:web|audio):\r?$/m).slice(1)
assert.equal(serviceBlocks.length, 2, "Show both TrueNAS services as separate blocks")
for (const block of serviceBlocks) {
    assert.match(block, /^    environment:\r?\n      [A-Z_]+: /m, "List API settings one per line")
    assert.ok(block.trim().split("\n").length <= yaml.trim().split("\n").length, "Keep each service as short as the single-service form")
}
const split = JSON.parse(execFileSync("docker", ["compose","-p","vocard-test","-f",splitPath,"config","--format","json"]))
assert.deepEqual(Object.keys(split.services).sort(), ["vocard-audio", "vocard-web"])
const {"vocard-web": web, "vocard-audio": sound} = split.services
const shared = {VOCARD_CLIENT_ID: "", VOCARD_DOMAIN: "", VOCARD_GUILD_ID: ""}
assert.deepEqual(web.environment, {...shared, VOCARD_CLIENT_SECRET: "", VOCARD_ROLE: "web-compact"})
assert.deepEqual(sound.environment, {...shared, SPOTIFY_CLIENT_ID: "", SPOTIFY_CLIENT_SECRET: "",
    VOCARD_ROLE: "audio-compact", VOCARD_TOKEN: ""})
assert.deepEqual(web.ports, app.ports)
assert.equal(sound.ports, undefined)
assert.equal(web.cpu_shares, 256)
assert.equal(sound.cpu_shares, 1024)
assert.deepEqual(Object.keys(split.networks), ["default"])
assert.ok(!split.networks.default.external)
assert.ok(!split.networks.default.driver || split.networks.default.driver === "bridge")

assert.equal(split.volumes, undefined)
assert.deepEqual(sound.volumes, app.volumes)
const [data] = sound.volumes
assert.equal(data.type, "bind")
assert.ok(!data.read_only)
assert.deepEqual(web.volumes, [{...data, source: data.source + "/web", read_only: true}],
    "Only the web subdirectory should be visible in the dashboard, read-only")
for (const service of [web, sound]) {
    assert.equal(service.image, app.image)
    assert.equal(service.user, app.user)
    assert.equal(service.pull_policy, app.pull_policy)
    assert.equal(service.restart, app.restart)
    assert.equal(service.stop_grace_period, app.stop_grace_period)
    assert.equal(service.network_mode, undefined)
    assert.deepEqual(Object.keys(service.networks), ["default"])
}
console.log("TrueNAS YAML OK (latest and split)")

const audio = fs.readFileSync("docker/application.yml", "utf8")
const clientBlock = audio.split("clients:")[1].split("clientOptions:")[0]
const clients = Array.from(clientBlock.matchAll(/^\s*-\s+([A-Z_0-9]+)/gm), match => match[1])
assert.deepEqual(clients.slice(0, 3), ["MUSIC", "ANDROID_VR", "ANDROID_MUSIC"])
assert.ok(clients.includes("TV"), "keep the TV client as a fallback")
assert.deepEqual([...audio.matchAll(/^\s*bufferDurationMs:\s*(\d+)\s*$/gm)].map(m => +m[1]), [600])
assert.match(audio, /\bframeBufferDurationMs: 8000\s/)
assert.match(audio, /\bopusEncodingQuality: 10\s/)
assert.match(audio, /\bresamplingQuality: HIGH\s/)
console.log("Lavalink audio profile OK")
