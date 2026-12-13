const assert = require("node:assert/strict")
const fs = require("node:fs")
const {execFileSync} = require("node:child_process")

const required = ["VOCARD_DOMAIN","VOCARD_GUILD_ID","VOCARD_CLIENT_ID","VOCARD_CLIENT_SECRET","VOCARD_TOKEN"]
const spotify = ["SPOTIFY_CLIENT_ID","SPOTIFY_CLIENT_SECRET"]
const template = fs.readFileSync("deploy/docker/vocard.env.example", "utf8")
const assignments = template.split(/\r?\n/).filter(line => line && !line.startsWith("#"))
assert.deepEqual(assignments, [...required, ...spotify, "VOCARD_RADIO_URLS"].map(name => name + "="),
    "The public configuration example must contain empty fields only")

for (const variant of ["latest", "host"]) {
    const file = "deploy/docker/compose.truenas." + variant + ".yaml"
    const yaml = fs.readFileSync(file, "utf8")
    assert.ok(yaml.trim().split("\n").length <= 23, "Keep the TrueNAS example short")
    assert.doesNotMatch(yaml, /\b(?:build|include|privileged|env_file):|docker\.sock|\$\{/)
    const result = JSON.parse(execFileSync("docker", ["compose","-p","vocard-test","-f",file,"config","--format","json"]))
    const services = Object.values(result.services)
    assert.equal(services.length, 1)
    const [app] = services
    assert.match(app.image, /^ghcr\.io\/[a-z\d_.-]+\/[a-z\d_.-]+:latest$/)
    assert.equal(app.pull_policy,"always")
    assert.equal(app.restart,"unless-stopped")
    assert.deepEqual(app.volumes.map(vol => vol.target), ["/config"])
    assert.deepEqual(app.environment, Object.fromEntries(required.map(name => [name, ""])))
    for (const name of [...required, ...spotify]) {
        const prefix = spotify.includes(name) ? "# " : ""
        assert.ok(yaml.split("\n").some(line => line.trim().startsWith(prefix + name + ': ""') && line.includes(" # ")),
            "Explain field " + name)
    }
    if (variant === "latest") {
        assert.equal(app.ports, undefined)
        assert.equal(result.networks.default.external, true)
        assert.ok(result.services["vocard-web"])
    } else {
        assert.deepEqual(app.ports.map(port => [port.host_ip, port.target]), [["127.0.0.1",8080]])
    }
}
console.log("TrueNAS YAML OK")
