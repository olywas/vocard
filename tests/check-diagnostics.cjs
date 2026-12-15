const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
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

test("live samples preserve zero, show clock gaps and do not fill missing data with sparse legacy readings", () => {
    const live = [
        row(200, "AUDIO_LIVE", {quiet_max_ms: 0}),
        row(201, "AUDIO_LIVE", {}),
        row(206, "AUDIO_LIVE", {quiet_max_ms: 229}),
        row(208, "AUDIO_LIVE", {quiet_max_ms: 14})
    ].map(row => [Date.parse(row.time), row])
    const points = context.audioLivePoints(live, "quiet_max_ms", 1, series.udp)
    assert.deepEqual(Array.from(points, p => p.y), [229, null, 0, null, 229, null, 14])
    assert.equal(points.at(-2).x, 207500)
})

test("dense charts retain extremes, exact endpoint measurements and missing segments", () => {
    const points = Array.from({length: 3600}, (_, x) => ({x, y: 30}))
    points[777].y = 0
    points[781].y = 700
    points[1903].y = null
    points[1904].y = null
    const reduced = context.audioPlotPoints(points, 0, 3600, 300)
    assert.ok(reduced.length < points.length / 2)
    assert.ok(reduced.some(p => p.x === 777 && p.y === 0))
    assert.ok(reduced.some(p => p.x === 781 && p.y === 700))
    assert.ok(reduced.some(p => p.x === 1903 && p.y === null))
    assert.equal(reduced.at(-1), points.at(-1))
})

test("isolated readings stay visible on long charts even without an adjacent line", () => {
    const points = Array.from({length: 120}, (_, x) => ({x, y: null}))
    for (const i of [0, 3, 5, 6, 119]) points[i].y = 0
    const radius = context.audioPointRadius(points)
    for (const i of [0, 3, 119]) assert.ok(radius[i] > 0)
    for (const i of [1, 5, 6]) assert.equal(radius[i], 0)
    assert.equal(context.audioPointRadius(points.slice(0, 30)), 2)
    assert.equal(context.audioPointRadius(points.slice(10, 100)), 0)
})

function panelFixture(withPlot = false, {labels = {}, lang = "en", fields = ["quiet_max_ms"]} = {}) {
    const calls = [], streams = [], timers = new Map(), elements = new Map()
    const plots = []
    const settle = () => new Promise(resolve => setImmediate(resolve))
    function element() {
        const listeners = new Map()
        return {
            addEventListener(name, callback) { listeners.set(name, callback) },
            emit(name) { listeners.get(name)?.() },
            children: [],
            append(...items) { items.forEach(item => this.insertBefore(item, null)) },
            insertBefore(item, reference) {
                item.remove()
                const index = reference ? this.children.indexOf(reference) : this.children.length
                this.children.splice(index, 0, item)
                item.parent = this
            },
            remove() {
                if (!this.parent) return
                this.parent.children.splice(this.parent.children.indexOf(this), 1)
                this.parent = null
            },
            replaceChildren() { this.children = [] },
            querySelectorAll() { return [] },
            contains() { return false },
            closest() { return {getClientRects: () => [1]} },
            dataset: {},
            nextElementSibling: {},
            hidden: false,
            textContent: ""
        }
    }
    const document = Object.assign(element(), {
        documentElement: {lang},
        createElement: element,
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, element())
            return elements.get(id)
        }
    })
    const get = id => document.getElementById("audio-" + id)
    class EventSource {
        constructor(url) {
            this.url = url
            this.listeners = new Map()
            streams.push(this)
        }
        addEventListener(name, callback) { this.listeners.set(name, callback) }
        emit(name, payload) { this.listeners.get(name)?.({data: JSON.stringify(payload)}) }
        close() { this.closed = true }
    }
    class Chart {
        constructor(_canvas, config) {
            Object.assign(this, config)
            plots.push(this)
        }
        update() {}
        destroy() {}
    }
    let response, handle = 0
    const fixtures = {
        document, window: Object.assign(element(), {EventSource, Chart}), AbortController,
        MutationObserver: class { observe() {} },
        getComputedStyle: () => ({getPropertyValue: () => ""}),
        audioLabels: {live: "live", max: "max", ...labels},
        fetch: async (url, options) => {
            calls.push([url, options])
            return response
        },
        setTimeout(callback, delay) {
            timers.set(++handle, {callback, delay})
            return handle
        },
        clearTimeout(id) { timers.delete(id) }
    }
    get("range").value = "60"
    const output = element()
    if (withPlot) {
        const canvas = Object.assign(element(), {parentElement: {clientWidth: 350}})
        const series = fields.map((field, index) => ({
            dataset: {field},
            hasAttribute: () => false,
            querySelector: tag => tag === "dt" ? {textContent: field} : index === 0 ? output : element()
        }))
        const figure = {
            dataset: {unit: "ms"},
            querySelector: () => canvas,
            querySelectorAll: () => series
        }
        get("results").querySelectorAll = () => [figure]
    }
    vm.runInNewContext(script, fixtures)
    return {
        document, get, calls, streams, timers, plots, output,
        async open() {
            get("diagnostics").open = true
            get("diagnostics").emit("toggle")
            await settle()
        },
        async retry() {
            const [id, timer] = [...timers.entries()].sort((a, b) => a[1].delay - b[1].delay)[0]
            timers.delete(id)
            timer.callback()
            await settle()
        },
        respond(status, body) {
            response = {status, ok: status < 400, json: async () => body}
        }
    }
}

test("audio frame anomalies summarize minute counts, label voice ping and keep the JSON incident", async () => {
    const ui = panelFixture(false, {labels: {
        AUDIO_FRAME_GAP: "Audio frame anomaly",
        frameWindow: "Previous full minute",
        framesSent: "Frames sent",
        framesNulled: "Empty frames",
        frameDeficit: "Frame deficit",
        voicePing: "Discord voice ping",
        interruption: "Possible interruption"
    }})
    const event = row(10, "AUDIO_FRAME_GAP", {
        id: "9db2a123619543169fcbe42cfb210bad", sent: 2974, nulled: 3, deficit: 23, discord_ping_ms: 15
    })
    ui.respond(200, {generated_at: event.time, events: [event]})
    await ui.open()
    const [summary, payload] = ui.get("events").children[0].children
    const label = summary.children[1]
    assert.equal(label.textContent,
        "Audio frame anomaly · Previous full minute · Frames sent 2,974 · Empty frames 3 · Frame deficit 23 · Discord voice ping 15\u00a0ms")
    assert.equal(label.children[0].textContent, "Possible interruption")
    assert.deepEqual(JSON.parse(payload.textContent), event)
})

test("audio frame anomalies show an excess, preserve measured zero and omit unknown values in Polish", async () => {
    const ui = panelFixture(false, {lang: "pl", labels: {
        AUDIO_FRAME_GAP: "Nieprawidłowość ramek audio",
        frameWindow: "Poprzednia pełna minuta",
        framesNulled: "Puste ramki",
        frameExcess: "Nadmiar ramek"
    }})
    const event = row(10, "AUDIO_FRAME_GAP", {sent: "unknown", nulled: 0, deficit: -2, discord_ping_ms: "unknown"})
    ui.respond(200, {generated_at: event.time, events: [event]})
    await ui.open()
    const label = ui.get("events").children[0].children[0].children[1]
    assert.equal(label.textContent, "Nieprawidłowość ramek audio · Poprzednia pełna minuta · Puste ramki 0 · Nadmiar ramek 2")
})

test("automatic empty channel disconnects are distinct from manual ones, including failed attempts", async () => {
    const ui = panelFixture(false, {labels: {
        disconnect: "Disconnect", empty_channel: "No listeners for a minute", automatic: "Automatic", failed: "Failed"
    }})
    const action = {action: "disconnect", outcome: "requested"}
    const auto = {...action, origin: "automatic", reason: "empty_channel"}
    const events = [
        row(1, "AUDIO_CONTROL", action),
        row(2, "AUDIO_CONTROL", auto),
        row(3, "AUDIO_CONTROL", {...auto, outcome: "failed"})
    ]
    ui.respond(200, {generated_at: events.at(-1).time, events})
    await ui.open()
    const labels = ui.get("events").children.map(item => item.children[0].children[1].textContent)
    assert.deepEqual(labels, ["Disconnect · No listeners for a minute · Automatic · Failed",
        "Disconnect · No listeners for a minute · Automatic", "Disconnect"])
})

test("UDP silence, Java pauses and high voice ping show the measurement for their event type", async () => {
    const ui = panelFixture(false, {labels: {
        AUDIO_UDP_GAP: "UDP transmission gap", AUDIO_JVM_PAUSE: "Java pause", AUDIO_VOICE_PING: "High voice ping"
    }})
    const events = [
        row(10, "AUDIO_UDP_GAP", {gap_ms: 229, discord_ping_ms: 15}),
        row(11, "AUDIO_JVM_PAUSE", {pause_ms: 31.25}),
        row(12, "AUDIO_VOICE_PING", {discord_ping_ms: 500}),
        row(13, "AUDIO_NODE_DISCONNECTED", {discord_ping_ms: 15}),
        row(14, "AUDIO_MEMORY", {anon_bytes: 4096})
    ]
    ui.respond(200, {generated_at: events.at(-1).time, events})
    await ui.open()
    const labels = ui.get("events").children.map(item => item.children[0].children[1].textContent)
    assert.deepEqual(labels, ["AUDIO_NODE_DISCONNECTED", "High voice ping · 500\u00a0ms",
        "Java pause · 31.25\u00a0ms", "UDP transmission gap · 229\u00a0ms"])
})

test("open diagnostics loads history and starts a dedicated live connection", async () => {
    const ui = panelFixture()
    ui.respond(200, {generated_at: "2026-12-13T10:00:00Z", events: []})
    await ui.open()
    assert.deepEqual(ui.calls.map(call => call[0]), ["/api/audio-report"])
    assert.equal(ui.streams.length, 1)
    assert.equal(ui.streams[0].url.split("?")[0], "/api/audio-report/live")
    ui.document.hidden = true
    ui.document.emit("visibilitychange")
    assert.equal(ui.streams[0].closed, true)
    assert.equal(ui.timers.size, 0)
})

test("interrupted live connection reloads history and stops when the session expires", async () => {
    const ui = panelFixture()
    ui.respond(200, {generated_at: "2026-12-13T10:00:00Z", events: []})
    await ui.open()
    assert.ok(ui.streams[0])
    ui.streams[0].onerror()
    assert.equal(ui.streams[0].closed, true)
    ui.respond(401, {code: "AUDIO_REPORT_SIGN_IN_REQUIRED", reference: "ref-test"})
    await ui.retry()
    assert.deepEqual(ui.calls.map(call => call[0]), ["/api/audio-report", "/api/audio-report"])
    assert.equal(ui.streams.length, 1)
    assert.equal(ui.get("error").hidden, false)
    assert.match(ui.get("error").textContent, /AUDIO_REPORT_SIGN_IN_REQUIRED · ref-test/)
    assert.equal(ui.get("results").hidden, true)
    assert.equal(ui.get("download").disabled, true)
    assert.equal(ui.timers.size, 0)
})

test("stream permission errors immediately clear sensitive results and cancel automatic retries", async () => {
    const ui = panelFixture()
    ui.respond(200, {generated_at: "2026-12-13T10:00:00Z", events: []})
    await ui.open()
    assert.ok(ui.streams[0])
    ui.streams[0].emit("problem", {status: 403, code: "AUDIO_REPORT_ACCESS_DENIED", reference: "ref-live"})
    assert.equal(ui.streams[0].closed, true)
    assert.equal(ui.get("error").hidden, false)
    assert.match(ui.get("error").textContent, /AUDIO_REPORT_ACCESS_DENIED · ref-live/)
    assert.equal(ui.get("results").hidden, true)
    assert.equal(ui.timers.size, 0)
})

test("live replay updates a chart once per sample and keeps event details available", async () => {
    const ui = panelFixture(true)
    const first = row(10, "AUDIO_LIVE", {quiet_max_ms: 0, playing: true})
    const gap = row(10, "AUDIO_UDP_GAP", {gap_ms: 229})
    ui.respond(200, {generated_at: first.time, events: [first, gap]})
    await ui.open()
    assert.ok(ui.streams[0])
    assert.ok(ui.plots[0])
    const detail = ui.get("events").children[0]
    detail.open = true
    const live = ui.streams[0]
    const next = row(11, "AUDIO_LIVE", {quiet_max_ms: 229, playing: true})
    live.onmessage({data: JSON.stringify({
        generated_at: next.time, events: [first, {gap_ms: 229, time: gap.time, event: gap.event}, next]
    })})
    assert.equal(ui.calls.length, 1)
    assert.equal(ui.plots.length, 1)
    assert.equal(ui.get("status").textContent, "live")
    assert.deepEqual(Array.from(ui.plots[0].data.datasets[0].data, p => p.y), [0, 229])
    assert.equal(ui.output.textContent, "229\u00a0ms · max 229\u00a0ms")
    assert.deepEqual(ui.get("events").children, [detail])
    assert.equal(detail.open, true)
    live.onmessage({data: JSON.stringify({generated_at: row(16, "AUDIO_LIVE").time, events: []})})
    assert.equal(ui.output.textContent, "— · max 229\u00a0ms")
})

test("reconnecting backfills chart samples and ignores messages from the closed stream", async () => {
    const ui = panelFixture(true)
    const first = row(10, "AUDIO_LIVE", {quiet_max_ms: 3})
    ui.respond(200, {generated_at: first.time, events: [first]})
    await ui.open()
    const old = ui.streams[0]
    old.onerror()
    const backfill = row(11, "AUDIO_LIVE", {quiet_max_ms: 253})
    const latest = row(12, "AUDIO_LIVE", {quiet_max_ms: 25})
    ui.respond(200, {generated_at: latest.time, events: [first, backfill, latest]})
    await ui.retry()
    assert.equal(ui.streams.length, 2)
    assert.equal(ui.get("error").hidden, false)
    old.onmessage({data: JSON.stringify({generated_at: backfill.time, events: [
        row(11, "AUDIO_LIVE", {quiet_max_ms: 700})
    ]})})
    ui.streams[1].onmessage({data: JSON.stringify({generated_at: latest.time, events: [latest]})})
    assert.equal(ui.get("error").hidden, true)
    assert.deepEqual(Array.from(ui.plots[0].data.datasets[0].data, p => p.y), [3, 253, 25])
})

test("the 19:42:18 engine window aligns with UDP and sender samples on their own clocks", async () => {
    const fields = ["koe_queue_full_ticks", "opus_fps", "buffer_ms", "quiet_max_ms", "sender_wait_ms", "sender_interval_ms"]
    const ui = panelFixture(true, {fields})
    const sample = {event: "AUDIO_LIVE", time: "2026-12-14T19:42:19.502+01:00", engine_age_ms: 1000,
        koe_queue_full_ticks: 11, opus_fps: 50, buffer_ms: 8020, quiet_max_ms: 176, sender_wait_ms: 3, sender_interval_ms: 1000}
    ui.respond(200, {generated_at: sample.time, events: [sample]})
    await ui.open()
    const plot = ui.plots[0]
    const datasets = plot.data.datasets.map(dataset => dataset.data[0])
    const engineEnd = Date.parse("2026-12-14T19:42:18.502+01:00")
    const botEnd = Date.parse(sample.time)
    assert.deepEqual(Array.from(datasets, p => p.x), [engineEnd, engineEnd, engineEnd, botEnd, botEnd, botEnd])
    assert.deepEqual(Array.from(datasets, p => p.y), [11, 50, 8020, 176, 3, 1000])
    const tooltip = plot.options.plugins.tooltip.callbacks
    assert.match(tooltip.title([{parsed: datasets[0]}]), /18[.,]502/)
    assert.match(tooltip.title([{parsed: datasets[3]}]), /19[.,]502/)
})

test("Java points are sorted by measurement time, de-duplicated and preserve legacy readings and gaps", async () => {
    const ui = panelFixture(true, {fields: ["koe_poll_ticks"]})
    const samples = [
        row(1, "AUDIO_LIVE", {koe_poll_ticks: 42}),
        row(6, "AUDIO_LIVE", {engine_age_ms: 2000, koe_poll_ticks: 31}),
        row(6.5, "AUDIO_LIVE", {engine_age_ms: 2500, koe_poll_ticks: 31}),
        row(7, "AUDIO_LIVE", {engine_age_ms: 200, koe_poll_ticks: 50}),
        row(8, "AUDIO_LIVE", {engine_age_ms: 2500, koe_poll_ticks: 0}),
        row(9, "AUDIO_LIVE", {quiet_max_ms: 4}),
        row(10, "AUDIO_LIVE", {engine_age_ms: 3000, koe_poll_ticks: 123}),
        row(11, "AUDIO_LIVE", {engine_age_ms: -50, koe_poll_ticks: 234}),
        row(12, "AUDIO_LIVE", {engine_age_ms: 200}),
    ]
    ui.respond(200, {generated_at: samples.at(-1).time, events: samples})
    await ui.open()
    const data = ui.plots[0].data.datasets[0].data
    assert.deepEqual(Array.from(data, ({x, y}) => [x, y]), [
        [1000, 42], [2500, null], [4000, 31], [5500, 0], [6800, 50], [8300, null], [11800, null]
    ])
    assert.equal(ui.output.textContent, "— · max 50\u00a0ms")
})

test("the visible range and freshness use Java measurement time", async () => {
    const ui = panelFixture(true, {fields: ["koe_poll_gap_ms", "quiet_max_ms"]})
    ui.get("range").value = "1"
    const samples = [
        row(40.50, "AUDIO_LIVE", {engine_age_ms: 1000, koe_poll_gap_ms: 505, quiet_max_ms: 515}),
        row(42, "AUDIO_LIVE", {engine_age_ms: 2000, koe_poll_gap_ms: 27}),
        row(99, "AUDIO_LIVE", {engine_age_ms: 2000, koe_poll_gap_ms: 33}),
    ]
    ui.respond(200, {generated_at: row(100, "AUDIO_LIVE").time, events: samples})
    await ui.open()
    const [engine, udp] = ui.plots[0].data.datasets
    assert.deepEqual(Array.from(engine.data.filter(p => p.y !== null), ({x, y}) => [x, y]), [[40000, 27], [97000, 33]])
    assert.deepEqual(Array.from(udp.data.filter(p => p.y !== null), ({x, y}) => [x, y]), [[40500, 515]])
    assert.equal(ui.output.textContent, "— · max 33\u00a0ms")
})

test("Koe retry and silence counters follow the engine clock and stay absent in older reports", async () => {
    const ui = panelFixture(true, {fields: ["koe_deferred_misses", "koe_silence_frames"]})
    ui.respond(200, {generated_at: row(11, "AUDIO_LIVE").time, events: [
        row(9, "AUDIO_LIVE", {engine_age_ms: 1000}),
        row(10, "AUDIO_LIVE", {engine_age_ms: 1000, koe_deferred_misses: 1, koe_silence_frames: 0}),
        row(11, "AUDIO_LIVE", {engine_age_ms: 1000, koe_deferred_misses: 0, koe_silence_frames: 5}),
    ]})
    await ui.open()
    const points = Array.from(ui.plots[0].data.datasets, series => Array.from(series.data, p => [p.x, p.y]))
    assert.deepEqual(points, [
        [[8000, null], [9000, 1], [10000, 0]],
        [[8000, null], [9000, 0], [10000, 5]],
    ])
})

test("sender charts map every measured Koe field once and explain both ping paths", () => {
    const html = fs.readFileSync("src/dashboard/templates/audio-diagnostics.html", "utf8")
    const fields = fs.readFileSync("src/bot/audio_live.py", "utf8").match(/'koe_\w+'/g)
    const details = html.split('id="audio-more"')[1].split('</details>')[0]
    assert.equal(fields.length, 16)
    for (const field of fields) assert.equal(details.split('"' + field.slice(1, -1) + '"').length, 2, field)
    assert.match(html, /Neither measures when a listener hears the sound/)
})
