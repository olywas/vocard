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
assert.deepEqual(fs.readdirSync("deploy/docker").filter(name => /\.ya?ml$/i.test(name)), [file],
    "Ship one TrueNAS Compose example")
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
console.log("TrueNAS YAML OK")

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
