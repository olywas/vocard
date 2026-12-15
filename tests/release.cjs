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
const split = JSON.parse(execFileSync("docker", ["compose","-p","vocard-test","-f",splitPath,"config","--format","json"]))
assert.deepEqual(Object.keys(split.services).sort(), ["vocard-audio", "vocard-web"])
const {"vocard-web": web, "vocard-audio": sound} = split.services
const shared = {VOCARD_CLIENT_ID: "", VOCARD_DOMAIN: "", VOCARD_GUILD_ID: ""}
assert.deepEqual(web.environment, {...shared, VOCARD_CLIENT_SECRET: "", VOCARD_ROLE: "web"})
assert.deepEqual(sound.environment, {...shared, SPOTIFY_CLIENT_ID: "", SPOTIFY_CLIENT_SECRET: "",
    VOCARD_RADIO_URLS: "", VOCARD_ROLE: "audio", VOCARD_TOKEN: ""})
assert.deepEqual(web.ports, app.ports)
assert.equal(sound.ports, undefined)
assert.equal(web.cpu_shares, 256)
assert.equal(sound.cpu_shares, 1024)
assert.deepEqual(Object.keys(split.networks), ["default"])
assert.ok(!split.networks.default.external)
assert.ok(!split.networks.default.driver || split.networks.default.driver === "bridge")

const sharedPaths = ["/run/vocard-link", "/tmp/vocard-audio", "/tmp/vocard-jvm"]
assert.deepEqual(web.volumes.map(vol => vol.target).sort(), sharedPaths)
assert.deepEqual(sound.volumes.map(vol => vol.target).sort(), ["/config", ...sharedPaths])
assert.deepEqual(sound.volumes.find(vol => vol.target === "/config"), app.volumes[0])
for (const target of sharedPaths) {
    const read = web.volumes.find(vol => vol.target === target)
    const write = sound.volumes.find(vol => vol.target === target)
    assert.equal(read.type, "volume")
    assert.equal(write.type, "volume")
    assert.equal(read.read_only, true)
    assert.ok(!write.read_only)
    assert.equal(read.source, write.source)
    assert.ok(split.volumes[read.source] && !split.volumes[read.source].external)
}
assert.deepEqual(Object.keys(split.volumes).sort(), web.volumes.map(vol => vol.source).sort())
for (const service of [web, sound]) {
    assert.equal(service.image, "ghcr.io/olywas/vocard:1.4.0-beta.1")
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
