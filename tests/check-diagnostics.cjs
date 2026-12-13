const assert = require("node:assert/strict")
const fs = require("node:fs")
const vm = require("node:vm")
const script = fs.readFileSync("src/dashboard/assets/js/diagnostics.js", "utf8")
const context = { document: {getElementById: () => null} }
vm.runInNewContext(script, context)
const row = (sec, event, fields) => ({event, time: new Date(sec * 1000).toISOString(), ...fields})
const readings = [
    row(10, "AUDIO_PLAYBACK_STATS", {discord_ping_ms: 0}),
    row(13, "AUDIO_CONTROL", {action:"stop"}),
    row(70, "AUDIO_FRAME_GAP", {discord_ping_ms:"unknown"}),
    row(130, "AUDIO_PLAYBACK_STATS", {discord_ping_ms:30}),
    row(175, "AUDIO_UDP_WINDOW", {quiet_max_ms:229, gaps:1}),
    row(176, "AUDIO_UDP_GAP", {gap_ms:229}),
    row(180, "AUDIO_VOICE_PING", {discord_ping_ms:500}),
    row(300, "AUDIO_UDP_WINDOW", {quiet_max_ms:0, gaps:0})
]
const series = JSON.parse(JSON.stringify(context.audioSeries(readings)))
assert.deepEqual(series.ping.map(p => p.y), [0, null, 30, 500])
assert.deepEqual(series.udp.map(p => p.y), [229, null, 0])
assert.equal(series.udp[0].x, 175000)
assert.deepEqual(JSON.parse(JSON.stringify(context.audioSeries([]))), {ping: [], udp: []})
console.log("Audio charts preserve unknowns, measured zeroes and breaks between sessions")
