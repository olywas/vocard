const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
const vm = require("node:vm")

const path = "src/dashboard/assets/js/dj-console.js"
const source = fs.existsSync(path) ? fs.readFileSync(path, "utf8") : ""
const playerSource = fs.readFileSync("src/dashboard/assets/js/objects.js", "utf8")
const stored = new Map()
let storageAvailable = true
const timers = new Map()
let timerId = 0
const dj = vm.runInNewContext(source + "\n" + playerSource + `\n;({
    db: typeof djEqDb === "function" ? djEqDb : null,
    weights: typeof djEqWeights === "function" ? djEqWeights : null,
    mixer: typeof DjMixer === "undefined" ? null : DjMixer,
    cues: typeof DjCues === "undefined" ? null : DjCues,
    writes: typeof DjWrites === "undefined" ? null : DjWrites,
    next: typeof djNextTrack === "undefined" ? null : djNextTrack,
    console: typeof DjConsole === "undefined" ? null : DjConsole,
    effects: typeof djEffectOrder === "undefined" ? null : djEffectOrder,
    effectChange: typeof djEffectChange === "undefined" ? null : djEffectChange,
    seekTo: Player.prototype.seekTo,
})`, {
    setTimeout(callback) { timers.set(++timerId, callback); return timerId },
    clearTimeout(id) { timers.delete(id) },
    performance: { now: () => 10_000 },
    msToReadableTime: position => `${position} ms`,
    document: { createElement: effectElement },
    capitalize: text => text,
    localeTexts: {
        effects: { tags: {
            karaoke: "Karaoke", eightD: "8D", tremolo: "Tremolo", vibrato: "Vibrato",
            rotation: "Rotation", nightcore: "Nightcore", vaporwave: "Vaporwave",
            distortion: "Distortion", lowpass: "Low-pass",
        } },
        dj: {
            noTrack: "No track",
            noNextTrack: "No upcoming track",
            overlapTime: "Overlap {0} s",
            overlapDuration: "Overlap duration",
            fadeOut: "Fade out {0} s",
            fadeIn: "Fade in {0} s",
            transitionDuration: "Transition duration",
            transitionQueue: "Add another track to the queue.",
            transitionOffset: "Queue a track that starts from the beginning.",
            transitionMixing: "Mixing tracks",
            transitionOverlap: "Mix power",
            transitionPreview: "Mix preview",
            transitionCut: "No overlap",
            transitionPreparing: "Preparing the next track…",
            transitionPlay: "Play a track to start a transition.",
            effectImmediate: "Immediately",
        },
    },
    formatString: (template, value) => template.replace("{0}", value),
    preferences: {
        getItem: key => storageAvailable ? stored.get(key) ?? null : null,
        setItem: (key, value) => { if (storageAvailable) stored.set(key, value) },
    },
})

test("three knobs read and edit the same fifteen bands", () => {
    assert.ok(dj.mixer, "DJ mixer is available")
    const mixer = new dj.mixer({ equalizer: [0.2, 0, 0, 0, 0.3, ...Array(10).fill(0.1)] })
    assert.equal(mixer.groupGain(0), 0.1)
    const gain = mixer.changeGroup(0, -0.15)
    assert.deepEqual(Array.from(gain), [-0.05, -0.25, -0.25, -0.25, 0.05, ...Array(10).fill(0.1)])
    const updated = new dj.mixer({ equalizer: gain })
    assert.deepEqual(Array.from(updated.changeBand(2, 0.65)).slice(0, 5), [-0.05, -0.25, 0.65, -0.25, 0.05])
})

test("tempo steps and semitones stay in the IPC range", () => {
    assert.ok(dj.mixer, "DJ mixer is available")
    const mixer = new dj.mixer({ speed: 1.99, pitch: 2 ** (3 / 12) })
    assert.equal(mixer.step("speed", 1), 2)
    assert.equal(mixer.semitones, 3)
    assert.ok(Math.abs(mixer.step("pitch", -1) - 1.122462048) < 0.000001)
    assert.equal(new dj.mixer({ pitch: 0.5 }).step("pitch", -1), 0.5)
})

test("equalizer presets send fifteen gains and a manual edit selects Custom", () => {
    assert.ok(dj.mixer, "DJ mixer is available")
    const mixer = new dj.mixer()
    const bass = mixer.applyPreset("bass")
    assert.equal(bass.length, 15)
    assert.ok(bass[0] > bass[9] && bass[2] > bass[6])
    const preset = new dj.mixer({ equalizer: bass })
    assert.equal(preset.preset, "bass")
    assert.equal(new dj.mixer({ equalizer: preset.changeBand(2, 0) }).preset, "custom")
    assert.equal(mixer.applyPreset("custom"), null)
})

test("cue points follow a track occurrence through a history clear", () => {
    const deck = makeDeck([])
    const cues = deck.cues
    const track = deck.player.currentTrack
    deck.player.currentQueuePosition = 2
    deck.syncPlayback()
    assert.equal(cues.activate(0, 12_345), null)
    assert.equal(cues.activate(0, 25_000), 12_345)
    deck.player.currentQueuePosition = 0
    deck.syncPlayback()
    assert.equal(cues.activate(0, 25_000), 12_345)
    deck.player.currentTrack = { ...track }
    deck.syncPlayback()
    assert.equal(cues.activate(0, 25_000), null)
    assert.equal(cues.activate(0, 20_000), 25_000)
    deck.player.currentTrack = { ...track, isStream: true }
    deck.syncPlayback()
    assert.equal(cues.activate(0, 20_000), null)
    assert.equal(cues.points[0], null)
})

test("successive keyboard seeks accumulate before the server replies", () => {
    const listeners = new Map()
    const seeks = []
    const deck = Object.create(dj.console.prototype)
    const track = { trackId: "track", length: 60_000 }
    deck.player = { guildId: "guild", isConnected: true, isDJ: true, currentTrack: track,
        currentPosition: 10_000, seekTo: value => seeks.push(value) }
    deck.ready = true
    deck.renderPosition = () => {}
    deck.nodes = { record: { addEventListener: (type, listener) => listeners.set(type, listener) } }
    deck.bindDeck()
    const right = { key: "ArrowRight", preventDefault() {}, stopPropagation() {} }
    listeners.get("keydown")(right)
    listeners.get("keydown")(right)
    assert.deepEqual(seeks, [15_000, 20_000])
    timers.clear()
})

function makeVinyl() {
    const deck = makeDeck([])
    const seeks = []
    const messages = []
    const listeners = new Map()
    const css = new Map()
    const time = {}
    deck.player.currentTrack.length = 180_000
    deck.player.currentPosition = 60_000
    deck.player.seekTo = dj.seekTo
    deck.player.send = message => {
        seeks.push(message.position)
        messages.push({ ...message })
    }
    deck.nodes = {
        record: {
            addEventListener: (type, listener) => listeners.set(type, listener),
            setAttribute() {}, setPointerCapture() {}, focus() {},
            clientWidth: 300,
            getBoundingClientRect: () => ({ left: 250, top: 100, width: 300, height: 300 }),
            style: { setProperty: (key, value) => css.set(key, value) },
        },
        "scrub-time": time,
    }
    deck.bindDeck()
    const point = (type, clientX, clientY, label = false, coalesced) => listeners.get(type)({
        clientX, clientY, button: 0, isPrimary: true, pointerId: 1,
        target: { closest: () => label ? {} : null }, preventDefault() {},
        getCoalescedEvents: () => coalesced ?? [],
    })
    const angle = (type, degrees) => point(type, 400 + 120 * Math.cos(degrees * Math.PI / 180), 250 + 120 * Math.sin(degrees * Math.PI / 180))
    return { deck, seeks, messages, time, css, point, angle }
}

test("the platter tracks two complete turns through the angle boundary and seeks once", () => {
    const { angle, seeks, time, css } = makeVinyl()
    angle("pointerdown", 170)
    angle("pointermove", 190)
    assert.equal(Math.round(parseFloat(css.get("--dj-scrub"))), 20)
    assert.equal(time.textContent, "61333 ms")
    assert.deepEqual(seeks, [])
    for (const degrees of [260, 350, 440, 530, 620, 710, 800, 890]) angle("pointermove", degrees)
    assert.equal(Math.round(parseFloat(css.get("--dj-scrub"))), 720)
    angle("pointerup", 890)
    assert.deepEqual(seeks, [108_000])
    assert.equal(time.textContent, "108000 ms")
    timers.clear()
})

test("dragging the center label horizontally seeks across the track", () => {
    const { point, seeks, time } = makeVinyl()
    point("pointerdown", 400, 250, true)
    point("pointermove", 550, 280)
    assert.equal(time.textContent, "150000 ms")
    assert.deepEqual(seeks, [])
    point("pointerup", 600, 280)
    assert.deepEqual(seeks, [179_999])
    timers.clear()
})

test("a fast turn uses intermediate pointer samples instead of reversing direction", () => {
    const { angle, point, seeks } = makeVinyl()
    angle("pointerdown", 0)
    point("pointermove", 400, 130, false, [{ clientX: 400, clientY: 370 }, { clientX: 280, clientY: 250 }])
    angle("pointerup", 270)
    assert.deepEqual(seeks, [78_000])
    timers.clear()
})

test("the DJ sends the current playback ID with the seek while other player seeks omit it", () => {
    const { angle, deck, messages } = makeVinyl()
    deck.render = () => {}
    deck.receive({ op: "initPlayer", mixer: {}, transition: { active: false }, playbackId: "playing-01" })
    angle("pointerdown", 0)
    angle("pointermove", 90)
    angle("pointerup", 90)
    deck.player.seekTo(5000)
    assert.deepEqual(messages, [
        { op: "updatePosition", position: 66_000, playbackId: "playing-01" },
        { op: "updatePosition", position: 5000 },
    ])
    timers.clear()
})

test("a quarter turn retains its angle after release until playback changes", () => {
    const { angle, css, deck } = makeVinyl()
    angle("pointerdown", 0)
    angle("pointermove", 90)
    assert.equal(css.get("--dj-scrub"), "90deg")
    angle("pointerup", 90)
    assert.equal(css.get("--dj-scrub"), "90deg")
    deck.player.currentTrack = { trackId: "next", length: 60_000 }
    deck.syncPlayback()
    deck.renderPosition()
    assert.equal(css.get("--dj-scrub"), "0deg")
})

test("a canceled turn, track change, stationary click, and live stream do not seek", () => {
    const { deck, point, angle, seeks } = makeVinyl()
    angle("pointerdown", 0)
    angle("pointermove", 90)
    point("pointercancel", 400, 370)
    angle("pointerup", 180)
    angle("pointerdown", 0)
    angle("pointermove", 180)
    deck.player.currentTrack = { trackId: "next", length: 180_000 }
    deck.syncPlayback()
    angle("pointerup", 180)
    angle("pointerdown", 0)
    angle("pointerup", 0)
    deck.player.currentTrack = { trackId: "live", length: 180_000, isStream: true }
    deck.syncPlayback()
    angle("pointerdown", 0)
    angle("pointerup", 70)
    assert.deepEqual(seeks, [])
})

test("the vinyl marker spins during playback and stops for a pause, touch gesture, or missing track", () => {
    const deck = makeDeck([])
    const attributes = new Map()
    deck.nodes = { record: { setAttribute: (key, value) => attributes.set(key, value), style: { setProperty() {} } }, "scrub-time": {} }
    deck.renderPosition()
    assert.equal(attributes.get("data-dj-spinning"), "true")
    deck.player.isPaused = true
    deck.renderPosition()
    assert.equal(attributes.get("data-dj-spinning"), "false")
    deck.player.isPaused = false
    deck.gesture = { id: 1 }
    deck.renderPosition()
    assert.equal(attributes.get("data-dj-spinning"), "false")
    deck.gesture = null
    deck.player.currentTrack = null
    deck.renderPosition()
    assert.equal(attributes.get("data-dj-spinning"), "false")
})

test("transition selects the next queued track and cannot run in repeat-one or beyond the queue", () => {
    assert.ok(dj.next, "DJ next-track selection is available")
    const queue = [{ trackId: "a" }, { trackId: "b" }]
    assert.equal(dj.next({ queue, currentQueuePosition: 0, repeat: "off" }).trackId, "b")
    assert.equal(dj.next({ queue, currentQueuePosition: 1, repeat: "queue" }), undefined)
    assert.equal(dj.next({ queue, currentQueuePosition: 0, repeat: "track" }), undefined)
    assert.equal(dj.next({ queue, currentQueuePosition: 1, repeat: "off" }), undefined)
})

test("rapid edits keep the latest values while the prior write is in flight", () => {
    assert.ok(dj.writes, "DJ IPC queue is available")
    const messages = []
    const writes = new dj.writes(msg => messages.push(msg), () => {}, () => {})
    try {
        writes.submit("mixer", { speed: 1.01 })
        writes.submit("mixer", { speed: 1.02 })
        writes.submit("mixer", { pitch: 1.06 })
        assert.equal(messages.length, 1)
        assert.equal(writes.draft("mixer").speed, 1.02)
        writes.accept({ requestId: "unrelated", type: "mixer" }, true)
        assert.equal(messages.length, 1)
        writes.accept({ requestId: messages[0].requestId, type: "mixer" })
        assert.deepEqual({ ...messages[1], requestId: null }, {
            op: "updateFilter", type: "mixer", requestId: null, speed: 1.02, pitch: 1.06,
        })
        writes.accept({ requestId: messages[1].requestId, type: "mixer" })
        assert.deepEqual({ ...writes.draft("mixer") }, {})
    } finally {
        writes.reset()
    }
})

test("a timed-out write is not replayed and the later edit is sent", () => {
    const messages = []
    const failures = []
    const writes = new dj.writes(msg => messages.push(msg), () => {}, id => failures.push(id))
    try {
        writes.submit("mixer", { speed: 1.01 })
        writes.submit("mixer", { pitch: 1.06 })
        const [id, expire] = [...timers].at(-1)
        timers.delete(id)
        expire()
        assert.deepEqual(failures, [messages[0].requestId])
        assert.equal(messages.length, 2)
        assert.equal(messages[1].pitch, 1.06)
        assert.equal(messages[1].speed, undefined)
        assert.equal(writes.accept({ requestId: messages[0].requestId }), false)
    } finally {
        writes.reset()
    }
})

test("a stale queued command is discarded when playback is no longer available", () => {
    const messages = []
    let active = true
    const writes = new dj.writes(msg => messages.push(msg), () => {}, () => {}, () => active)
    try {
        writes.submit("mixer", { speed: 1.01 })
        writes.submit("transitionNow")
        active = false
        writes.accept({ requestId: messages[0].requestId })
        assert.equal(messages.length, 1)
        assert.equal(writes.has("transitionNow"), false)
    } finally {
        writes.reset()
    }
})

function makeDeck(messages) {
    const deck = Object.create(dj.console.prototype)
    deck.effectTimeNumber = new Intl.NumberFormat("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    deck.player = { guildId: "guild", isConnected: true, isDJ: true, currentTrack: { trackId: "one", length: 60_000 } }
    deck.ready = true
    deck.cues = new dj.cues()
    deck.writes = new dj.writes(msg => messages.push(msg), () => {}, () => {}, () => deck.canControl)
    deck.syncPlayback()
    return deck
}

function graphPart() {
    const attrs = {}, props = {}
    return {
        attrs, props, dataset: {},
        setAttribute: (key, value) => { attrs[key] = value },
        removeAttribute: key => { delete attrs[key] },
        style: { setProperty: (key, value) => { props[key] = value } },
    }
}

function makeTransitionDeck(messages = []) {
    const deck = makeDeck(messages)
    deck.player.currentTrack.title = "Original"
    deck.player.queue = [deck.currentTrack, { trackId: "two", title: "Next", length: 60_000 }]
    deck.player.currentQueuePosition = 0
    deck.page = { dataset: { djUser: "test" }, addEventListener() {} }
    deck.bands = []
    deck.knobs = []
    deck.durationNumber = new Intl.NumberFormat("pl", { maximumFractionDigits: 2 })
    const listeners = new Map()
    const parts = {}
    deck.nodes = new Proxy(parts, { get: (target, key) => {
        if (!Object.hasOwn(target, key)) {
            target[key] = { ...graphPart(), addEventListener: (type, cb) => listeners.set(`${key}:${type}`, cb) }
        }
        return target[key]
    } })
    deck.renderCover = (cover, track) => { cover.hidden = !track }
    deck.render = () => deck.renderTransition()
    deck.showIssue = () => {}
    deck.update = (state, op = "updateFilter") => deck.receive({
        op, playbackId: "one-1", mixer: {}, capabilities: { crossfade: true },
        transition: { active: false, crossfade: true, duration: 8, enabled: false, ...state },
    })
    deck.event = (key, type) => listeners.get(`${key}:${type}`)({ target: deck.nodes[key] })
    return deck
}

test("crossfade eligibility matches clipped tracks, tempo, and live slider changes", () => {
    const deck = makeTransitionDeck()
    deck.update({}, "initPlayer")
    assert.equal(deck.canTransition(), true)
    const next = deck.player.queue[1]
    next.isSeekable = false
    assert.equal(deck.transitionReason(), "transitionFinite")
    delete next.isSeekable
    next.endMs = 45_000
    assert.equal(deck.transitionReason(), "transitionClip")
    deck.render()
    assert.equal(deck.nodes["envelope-in"].attrs.d, "")
    delete next.endMs
    deck.receive({ op: "trackUpdate", playbackId: "one-1", trackId: "one", currentEndMs: 42_000 })
    assert.equal(deck.transitionReason(), "transitionClip")
    deck.receive({ op: "trackUpdate", playbackId: "one-1", trackId: "one", currentEndMs: 0 })
    next.startMs = 200
    assert.equal(deck.transitionReason(), "transitionOffset")
    delete next.startMs
    next.length = 12_020
    deck.receive({ op: "updateFilter", playbackTempo: 1.5 })
    assert.equal(deck.transitionReason(), "transitionShort")
    deck.previewDuration = 7.99
    assert.equal(deck.canTransition(), true)
    deck.previewDuration = 8
    next.length = 12_021
    assert.equal(deck.canTransition(), true)
    deck.nodes.graph.closest = () => ({ classList: { toggle() {} } })
    deck.showGraph(false)
    assert.ok(!deck.nodes["transition-now"].hidden)
})

test("the collapsed graph explains the empty queue and accepts automatic settings", () => {
    const messages = []
    const deck = makeTransitionDeck(messages)
    deck.nodes.graph.hidden = true
    deck.player.queue.pop()
    try {
        deck.update({}, "initPlayer")
        deck.bind()
        assert.equal(deck.nodes["transition-status"].textContent, "Add another track to the queue.")
        assert.equal(deck.nodes["transition-now"].disabled, true)
        assert.equal(deck.nodes["transition-enabled"].disabled, false)
        deck.nodes["transition-enabled"].checked = true
        deck.event("transition-enabled", "change")
        assert.equal(messages[0].enabled, true)
        deck.nodes.graph.hidden = false
        deck.render()
        assert.equal(deck.nodes["next-cover"].hidden, true)
        assert.equal(deck.nodes["next-title"].textContent, "No upcoming track")
        assert.equal(deck.nodes["envelope-in"].attrs.d, "")
        assert.equal(deck.nodes["axis-end"].textContent, "60000 ms")
        assert.equal(deck.nodes.graph.dataset.phase, undefined)
    } finally { deck.writes.reset() }
})

test("turning automation off removes the overlap until a manual mix actually starts", () => {
    const deck = makeTransitionDeck()
    deck.update({ enabled: true }, "initPlayer")
    assert.equal(deck.nodes.graph.dataset.mode, "mix")
    assert.equal(deck.nodes["graph-note"].textContent, "Mix preview")
    deck.update({ enabled: false })
    assert.equal(deck.nodes.graph.dataset.mode, "cut")
    assert.equal(deck.nodes["mix-duration"].hidden, true)
    assert.equal(deck.nodes["graph-note"].textContent, "No overlap")
    assert.equal(deck.nodes["transition-now"].disabled, false)
    const cut = () => ["out", "in"].map(key => deck.nodes[`envelope-${key}`].attrs.d)
    const paths = cut()
    assert.ok(paths.every(path => /^M[\d.]+ [\d.]+ H[\d.]+$/.test(path)))
    assert.ok(+paths[0].split("H")[1] < +paths[1].slice(1).split(" ")[0])
    deck.previewDuration = 1.15
    deck.render()
    assert.deepEqual(cut(), paths)
    deck.update({ active: true, phase: "preparing" })
    assert.equal(deck.nodes["mix-duration"].hidden, true)
    deck.update({ active: true, phase: "mix", phaseDurationMs: 1200, elapsedMs: 500 })
    assert.equal(deck.nodes.graph.dataset.mode, "mix")
    assert.equal(deck.nodes["mix-duration"].textContent, "Overlap 1,2 s")
    deck.update({})
    assert.equal(deck.nodes.graph.dataset.mode, "cut")
    assert.deepEqual(cut(), paths)
})

test("curve coordinates follow the rendered plot and meet at equal power", () => {
    const deck = makeTransitionDeck()
    const svg = deck.nodes.envelope
    for (const [width, height] of [[315, 80], [1248, 118], [2051, 142]]) {
        Object.assign(svg, {clientWidth: width, clientHeight: height})
        deck.update({ enabled: true }, "initPlayer")
        assert.equal(svg.attrs.viewBox, `0 0 ${width} ${height}`)
        const {start, end} = deck.activeEnvelope
        assert.ok(Math.abs((end - start) / width - 2 / 3) < 1e-6)
        for (const key of ["out","in"]) {
            const path = deck.nodes[`envelope-${key}`].attrs.d
            assert.match(path, / C/)
            assert.ok(path.includes(` ${width / 2} ${height / 2} `))
        }
    }
})

test("a missing or blocked second track has no crossfade preview", () => {
    const deck = makeTransitionDeck()
    deck.update({enabled:true}, "initPlayer")
    deck.player.queue[1].isStream = true
    deck.render()
    assert.equal(deck.nodes.graph.dataset.mode, "single")
    assert.equal(deck.nodes["mix-duration"].hidden, true)
    assert.equal(deck.nodes["envelope-in"].attrs.d, "")
    deck.player.queue[1].isStream = false
    deck.player.repeat = "track"
    deck.render()
    assert.equal(deck.nodes.graph.dataset.mode, "single")
    deck.player.repeat = "off"
    deck.update({crossfade:false,enabled:true})
    assert.equal(deck.nodes.graph.dataset.mode, "sequential")
    assert.equal(deck.nodes["mix-duration"].hidden, true)
    assert.equal(deck.nodes["fade-in"].hidden, false)
})

test("duration dragging changes the overlap width immediately and commits hundredths once", () => {
    const messages = []
    const deck = makeTransitionDeck(messages)
    try {
        deck.update({enabled:true}, "initPlayer")
        deck.bind()
        const oldWidth = deck.activeEnvelope.end - deck.activeEnvelope.start
        deck.nodes.duration.value = "2.31"
        deck.event("duration", "input")
        assert.equal(messages.length, 0)
        assert.equal(deck.nodes["duration-value"].textContent, "2,31 s")
        assert.ok(deck.activeEnvelope.end - deck.activeEnvelope.start < oldWidth)
        assert.equal(deck.nodes["mix-duration"].textContent, "Overlap 2,31 s")
        deck.event("duration", "change")
        assert.equal(messages.length, 1)
        assert.equal(messages[0].duration, 2.31)
    } finally { deck.writes.reset() }
})

test("mix uses the shortened engine duration, equal-power gains and corrected progress", () => {
    const deck = makeTransitionDeck()
    deck.update({}, "initPlayer")
    deck.update({ active: true, phase: "preparing", phaseDurationMs: 2000, elapsedMs: 0 })
    assert.equal(deck.nodes["transition-status"].textContent, "Preparing the next track…")
    deck.update({ active: true, phase: "mix", phaseDurationMs: 2000, elapsedMs: 1000 })
    assert.equal(deck.nodes["mix-duration"].textContent, "Overlap 2 s")
    assert.equal(deck.nodes["duration-value"].textContent, "8 s")
    // Display the squared gains of the two channels. Midpoint = 50% power each.
    assert.equal(deck.nodes.graph.props["--dj-out-y"], "50%")
    assert.equal(deck.nodes.graph.props["--dj-in-y"], "50%")
    assert.equal(deck.nodes.graph.props["--dj-playhead"], "50%")
    deck.update({ active: true, phase: "mix", phaseDurationMs: 1000, elapsedMs: 750 })
    assert.equal(deck.nodes["mix-duration"].textContent, "Overlap 1 s")
    assert.equal(deck.nodes.graph.props["--dj-playhead"], "55%")
    deck.update({})
    assert.equal(deck.nodes.graph.dataset.phase, undefined)
})

test("an active mix follows the engine when the next track loses preview eligibility", () => {
    const deck = makeTransitionDeck()
    deck.player.queue[1].length = 11_000
    deck.update({ enabled: true }, "initPlayer")
    assert.equal(deck.nodes.graph.dataset.mode, "mix")
    const transition = { active: true, crossfade: true, enabled: true, phase: "mix", duration: 8,
        phaseDurationMs: 2000, elapsedMs: 1000, playbackId: "one-1", targetTrackId: "two", targetQueuePosition: 2 }
    deck.receive({ op: "updateFilter", transition, playbackTempo: 1.5 })
    assert.equal(deck.nodes.graph.dataset.phase, "mix")
    assert.equal(deck.nodes["mix-duration"].textContent, "Overlap 2 s")
    assert.equal(deck.nodes.graph.props["--dj-playhead"], "50%")
    deck.receive({ op: "updateFilter", playbackTempo: 1.5,
        transition: { active: false, crossfade: true, enabled: true, duration: 8 } })
    assert.equal(deck.nodes.graph.dataset.mode, "single")
})

test("legacy sequential transitions accept finite tracks without seeking support", () => {
    const deck = makeTransitionDeck()
    deck.player.queue[0].isSeekable = false
    deck.player.queue[1].isSeekable = false
    deck.update({ crossfade: false, enabled: true }, "initPlayer")
    assert.equal(deck.canTransition(), true)
    assert.equal(deck.canSeek, false)
    assert.equal(deck.nodes.graph.dataset.mode, "sequential")
    deck.update({ crossfade: false, enabled: true, active: true, phase: "out", phaseDurationMs: 4000, elapsedMs: 2000 })
    assert.equal(deck.nodes.graph.dataset.phase, "out")
    assert.equal(deck.nodes["fade-out"].textContent, "Fade out 4 s")
    assert.equal(deck.nodes.graph.props["--dj-playhead"], "33.33%")
})

test("a native transition reports the offset of the queued track while legacy allows it", () => {
    const deck = makeTransitionDeck()
    deck.player.queue[1].position = 5000
    deck.update({}, "initPlayer")
    assert.equal(deck.nodes["transition-status"].textContent, "Queue a track that starts from the beginning.")
    assert.equal(deck.canTransition(), false)
    deck.update({ crossfade: false })
    assert.equal(deck.nodes.duration.attrs["aria-label"], "Transition duration")
    assert.equal(deck.canTransition(), true)
})

test("an idle player with queued tracks does not graph one as the current playback", () => {
    const deck = makeTransitionDeck()
    deck.receive({ op: "initPlayer", isPlaying: false, mixer: {},
        transition: { active: false, crossfade: true, duration: 4, enabled: true } })
    assert.equal(deck.nodes["transition-status"].textContent, "Play a track to start a transition.")
    assert.equal(deck.nodes["current-cover"].hidden, true)
    assert.equal(deck.nodes["graph-axis"].hidden, true)
})

test("the playhead advances between server updates and reduced motion stops frame scheduling", () => {
    const deck = makeTransitionDeck()
    let frame = null
    const motion = { matches: false }
    const view = {
        matchMedia: () => motion,
        requestAnimationFrame: callback => { frame = callback; return 1 },
        cancelAnimationFrame: () => { frame = null },
    }
    const graph = deck.nodes.graph
    graph.ownerDocument = { defaultView: view }
    deck.update({}, "initPlayer")
    deck.update({ active: true, phase: "mix", phaseDurationMs: 2000, elapsedMs: 500 })
    assert.equal(graph.props["--dj-playhead"], "41.67%")
    frame(10_500)
    assert.equal(graph.props["--dj-playhead"], "50%")
    motion.matches = true
    deck.update({ active: true, phase: "mix", phaseDurationMs: 2000, elapsedMs: 1500 })
    assert.equal(graph.props["--dj-playhead"], "58.33%")
    assert.equal(frame, null)
})

test("a stale or stalled mix clock cannot silently advance the playhead", () => {
    const deck = makeTransitionDeck()
    let frame
    const graph = deck.nodes.graph
    graph.ownerDocument = { defaultView: {
        matchMedia: () => ({ matches: false }),
        requestAnimationFrame: cb => { frame = cb; return 1 },
        cancelAnimationFrame: () => { frame = null },
    } }
    deck.update({}, "initPlayer")
    deck.update({ active: true, phase: "mix", phaseDurationMs: 2000, elapsedMs: 500,
        playbackId: "one-1", clockWindowMs: 450 })
    const tick = frame
    frame = null // requestAnimationFrame callbacks fire once
    tick(13_000)
    assert.equal(graph.props["--dj-playhead"], "49.17%")
    assert.equal(frame, null)
    deck.receiveClock({ playbackId: "one-1", elapsedMs: 800, stalled: true })
    assert.equal(graph.props["--dj-playhead"], "46.67%")
    assert.equal(frame, null)
    deck.receiveClock({ playbackId: "stale", elapsedMs: 1600, stalled: false })
    assert.equal(frame, null)
    deck.receiveClock({ playbackId: "one-1", elapsedMs: 1000, stalled: false })
    assert.equal(graph.props["--dj-playhead"], "50%")
    assert.equal(typeof frame, "function")
})

test("server-selected target and outgoing track stay visible through the queue update", () => {
    const deck = makeTransitionDeck()
    const selected = { trackId: "three", title: "Selected", length: 60_000 }
    deck.player.queue.push(selected)
    deck.update({}, "initPlayer")
    deck.update({ active: true, phase: "preparing", targetTrackId: "three", targetQueuePosition: 3 })
    assert.equal(deck.nodes["next-title"].textContent, "Selected")
    deck.player.currentTrack = selected
    deck.player.currentQueuePosition = 2
    deck.receive({ op: "trackUpdate", playbackId: "three-1", trackId: "three" })
    assert.equal(deck.nodes["current-title"].textContent, "Original")
    assert.equal(deck.nodes["next-title"].textContent, "Selected")
    deck.update({})
    assert.equal(deck.nodes["current-title"].textContent, "Selected")
    assert.equal(deck.nodes["next-title"].textContent, "No upcoming track")
})

test("the manual button requires the current playback ID and sends it with the queued action", () => {
    const messages = []
    const deck = makeDeck(messages)
    deck.player.queue = [deck.player.currentTrack, { trackId: "next", length: 60_000 }]
    deck.player.currentQueuePosition = 0
    deck.render = () => {}
    deck.showIssue = () => {}
    const listeners = new Map()
    deck.page = { addEventListener: (type, listener) => listeners.set(type, listener) }
    deck.bands = []
    deck.knobs = []
    deck.nodes = new Proxy({}, { get: () => ({ ...graphPart(), addEventListener() {} }) })
    deck.bind()
    const click = () => listeners.get("click")({ target: { closest: () => ({ dataset: { djPart: "transition-now" } }) } })
    try {
        deck.receive({ op: "initPlayer", mixer: {}, transition: { active: false } })
        assert.equal(deck.canTransition(), false)
        click()
        assert.equal(messages.length, 0)
        deck.receive({ op: "initPlayer", mixer: {}, transition: { active: false }, playbackId: "one-1" })
        assert.equal(deck.canTransition(), true)
        deck.writes.submit("mixer", { speed: 1.01 })
        click()
        assert.equal(messages.length, 1)
        deck.writes.accept({ requestId: messages[0].requestId })
        assert.equal(messages[1].type, "transitionNow")
        assert.equal(messages[1].playbackId, "one-1")
        deck.writes.accept({ requestId: messages[1].requestId })
        deck.receive({ op: "trackUpdate", trackId: "different-track", playbackId: "different-1" })
        assert.equal(deck.canTransition(), false)
    } finally {
        deck.writes.reset()
    }
})

test("a new playback ID invalidates a transition and cues for the same track", () => {
    const messages = []
    const deck = makeDeck(messages)
    deck.render = () => {}
    try {
        deck.receive({ op: "initPlayer", mixer: {}, transition: { active: false }, playbackId: "one-1" })
        deck.cues.activate(0, 15_000)
        deck.writes.submit("mixer", { speed: 1.01 })
        deck.writes.submit("transitionNow", { playbackId: "one-1" })
        deck.receive({ op: "trackUpdate", trackId: "one", playbackId: "one-2" })
        assert.equal(deck.cues.points[0], null)
        deck.writes.accept({ requestId: messages[0].requestId })
        assert.equal(messages.length, 1)
    } finally {
        deck.writes.reset()
    }
})

test("switching tracks preserves queued mixer edits and discards a queued manual transition", () => {
    const messages = []
    const deck = makeDeck(messages)
    try {
        deck.writes.submit("mixer", { speed: 1.01 })
        deck.writes.submit("transitionNow")
        deck.writes.submit("mixer", { pitch: 1.06 })
        deck.player.currentTrack = { trackId: "two", length: 125_000 }
        deck.syncPlayback()
        assert.equal(deck.writes.accept({ requestId: messages[0].requestId }), true)
        assert.equal(messages.length, 2)
        assert.equal(messages[1].type, "mixer")
        assert.equal(messages[1].pitch, 1.06)
    } finally {
        deck.writes.reset()
    }
})

test("an obsolete manual transition releases a pending settings write", () => {
    const messages = []
    const deck = makeDeck(messages)
    try {
        deck.writes.submit("transitionNow")
        deck.writes.submit("transition", { enabled: true, duration: 6 })
        deck.player.currentTrack = { trackId: "two", length: 125_000 }
        deck.syncPlayback()
        assert.equal(messages.length, 2)
        assert.equal(messages[1].type, "transition")
        assert.equal(messages[1].duration, 6)
        assert.equal(deck.writes.accept({ requestId: messages[0].requestId }), false)
    } finally {
        deck.writes.reset()
    }
})

test("an update from the legacy effects panel cannot confirm another action without an ID", () => {
    const messages = []
    const writes = new dj.writes(msg => messages.push(msg), () => {}, () => {})
    try {
        writes.submit("add", { tag: "rotation" })
        writes.submit("add", { tag: "karaoke" })
        assert.equal(writes.accept({ type: "add", filter: { tag: "karaoke" } }, true), false)
        assert.equal(messages.length, 1)
    } finally {
        writes.reset()
    }
})

test("the effects-off action preserves the manual mix", () => {
    assert.ok(dj.effectChange)
    assert.deepEqual({ ...dj.effectChange("none", false) }, { type: "resetEffects" })
})

function bindEffectControls(messages, user) {
    const deck = makeDeck(messages)
    const listeners = new Map()
    const select = { ...graphPart(), value: "1000", addEventListener: (type, listener) => listeners.set(`select-${type}`, listener) }
    deck.render = () => {}
    deck.showIssue = () => {}
    deck.page = { dataset: { djUser: user }, addEventListener: (type, listener) => listeners.set(type, listener) }
    deck.bands = []
    deck.knobs = []
    const exit = { ...graphPart(), value: "1000", addEventListener: (type, listener) => listeners.set(`exit-${type}`, listener) }
    const dummy = { ...graphPart(), addEventListener() {} }
    deck.nodes = new Proxy({ "effect-fade-time": select, "effect-exit-time": exit }, { get: (nodes, key) => nodes[key] ?? dummy })
    deck.bind()
    return {
        deck,
        select, exit,
        exitTime(value) {
            exit.value = value
            listeners.get("exit-change")?.({ target: exit })
        },
        change(value) {
            select.value = value
            listeners.get("select-input")?.({ target: select })
            listeners.get("select-change")?.({ target: select })
        },
        click(part, active = false) {
            listeners.get("click")({ target: { closest: () => ({ dataset: part, getAttribute: () => String(active) }) } })
        },
    }
}

test("the DJ sends the chosen fade once for enabling, removing, and clearing effects", () => {
    const messages = []
    const { click, change, exitTime, deck } = bindEffectControls(messages, "first-account")
    try {
        click({ djEffect: "vaporwave" })
        assert.deepEqual(messages.map(({ type, tag, fadeMs }) => [type, tag, fadeMs]), [["add", "vaporwave", 1000]])
        deck.writes.accept({ requestId: messages[0].requestId })
        exitTime("500")
        click({ djEffect: "vaporwave" }, true)
        deck.writes.accept({ requestId: messages[1].requestId })
        exitTime("0")
        click({ djEffect: "none" })
        assert.deepEqual(messages.map(({ type, tag, fadeMs }) => [type, tag, fadeMs]), [
            ["add", "vaporwave", 1000], ["remove", "vaporwave", 500], ["resetEffects", undefined, 0],
        ])
    } finally {
        deck.writes.reset()
    }
})

test("the fade preference is restored only for the same account", () => {
    const first = bindEffectControls([], "saved-account")
    first.change("3000")
    assert.equal(bindEffectControls([], "saved-account").select.value, "3000")
    assert.equal(bindEffectControls([], "other-account").select.value, "1000")
})

test("an unsaved fade still applies when the account storage is unavailable", () => {
    const messages = []
    storageAvailable = false
    const { change, click, deck } = bindEffectControls(messages, "without-storage")
    try {
        change("2000")
        click({ djEffect: "vaporwave" })
        assert.equal(messages[0].fadeMs, 2000)
        assert.equal(bindEffectControls([], "without-storage").select.value, "1000")
    } finally {
        deck.writes.reset()
        storageAvailable = true
    }
})

test("8D appears in the first row and all server effects stay in one ordered list", () => {
    assert.ok(dj.effects)
    const list = dj.effects(["8d", "rotation", "distortion", "vaporwave", "karaoke", "tremolo", "vibrato", "nightcore", "lowpass"])
    assert.deepEqual(Array.from(list), ["karaoke", "8d", "tremolo", "vibrato", "rotation", "nightcore", "vaporwave", "distortion", "lowpass"])
})

function effectElement() {
    const element = graphPart()
    element.children = []
    element.replaceChildren = (...children) => { element.children = children }
    element.append = (...children) => { element.children.push(...children) }
    element.getAttribute = key => element.attrs[key] ?? null
    return element
}

function makeEffectsDeck(messages = []) {
    const deck = makeDeck(messages)
    deck.player.filters = []
    deck.player.availableFilters = ["karaoke", "tremolo", "vibrato", "rotation", "distortion",
        "lowpass", "nightcore", "vaporwave", "8d"].map(tag => ({ tag }))
    const effects = effectElement()
    effects.dataset.djOffLabel = "Wyłącz efekty"
    deck.nodes = { effects }
    return deck
}

test("the OFF tile is first and all nine named server effects follow it", () => {
    const deck = makeEffectsDeck()
    deck.renderEffects()
    const { children } = deck.nodes.effects
    assert.deepEqual(children.map(button => button.children[1].textContent),
        ["OFF", "Karaoke", "8D", "Tremolo", "Vibrato", "Rotation", "Nightcore", "Vaporwave", "Distortion", "Low-pass"])
    assert.equal(children[0].getAttribute("aria-label"), "OFF · Wyłącz efekty")
})

test("compact low-pass tile keeps the full filter name available", () => {
    const deck = makeEffectsDeck()
    deck.nodes.effects.dataset.djLowpassLabel = "Filtr LP"
    deck.renderEffects()
    const tile = deck.nodes.effects.children.find(button => button.dataset.djEffect === "lowpass")
    assert.equal(tile.children[1].textContent, "Filtr LP")
    assert.equal(tile.title, "Low-pass")
    assert.equal(tile.getAttribute("aria-label"), "Filtr LP · Low-pass")
})

test("the English low-pass tile has a single accessible name", () => {
    const deck = makeEffectsDeck()
    deck.nodes.effects.dataset.djLowpassLabel = "Low-pass"
    deck.renderEffects()
    const tile = deck.nodes.effects.children.find(button => button.dataset.djEffect === "lowpass")
    assert.equal(tile.getAttribute("aria-label") ?? tile.children[1].textContent, "Low-pass")
})

test("the OFF tile shows confirmed state and locks during an effect write", () => {
    const messages = []
    const deck = makeEffectsDeck(messages)
    deck.effectFadeMs = 100
    deck.effectExitMs = 400
    deck.renderEffects()
    const [off, karaoke] = deck.nodes.effects.children
    assert.equal(off.getAttribute("aria-pressed"), "true")
    assert.equal(off.disabled, true)
    assert.equal(karaoke.disabled, false)

    deck.player.filters = [{ tag: "karaoke" }]
    deck.renderEffects()
    assert.equal(off.getAttribute("aria-pressed"), "false")
    assert.equal(off.disabled, false)
    assert.equal(karaoke.getAttribute("aria-pressed"), "true")
    assert.equal(karaoke.props["--dj-effect-duration"], "100ms")

    try {
        deck.writes.submit("resetEffects", { fadeMs: 400 })
        deck.renderEffects()
        assert.equal(off.getAttribute("aria-pressed"), "false")
        assert.equal(off.getAttribute("aria-busy"), "true")
        assert.equal(off.disabled, true)
        assert.equal(karaoke.disabled, true)

        deck.player.filters = []
        deck.writes.accept({ requestId: messages[0].requestId })
        deck.renderEffects()
        assert.equal(off.getAttribute("aria-pressed"), "true")
        assert.equal(off.getAttribute("aria-busy"), "false")
        assert.equal(karaoke.getAttribute("aria-pressed"), "false")
        assert.equal(karaoke.props["--dj-effect-duration"], "400ms")

        deck.player.filters = [{ tag: "karaoke" }]
        deck.player.isDJ = false
        deck.renderEffects()
        assert.equal(off.disabled, true)
        assert.equal(karaoke.disabled, true)
    } finally {
        deck.writes.reset()
    }
})

test("effect times keep hundredths of a second and zero when sent and restored", () => {
    const messages = []
    const controls = bindEffectControls(messages, "hundredths")
    try {
        controls.change("1370")
        controls.exitTime("0")
        controls.click({ djEffect: "8d" })
        assert.equal(messages[0].fadeMs, 1370)
        const replay = bindEffectControls([], "hundredths")
        assert.equal(replay.select.value, "1370")
        assert.equal(replay.exit.value, "0")
        assert.equal(replay.exit.attrs["aria-valuetext"], "0.00 s · Immediately")
    } finally { controls.deck.writes.reset() }
})

test("independent fade times migrate the previous shared preference and include longer releases", () => {
    stored.set("vocard.dj.effectFade.legacy", "2000")
    const messages = []
    const controls = bindEffectControls(messages, "legacy")
    try {
        assert.equal(controls.exit.value, "2000")
        controls.change("1500")
        controls.exitTime("5000")
        controls.click({ djEffect: "nightcore" })
        controls.deck.writes.accept({ requestId: messages[0].requestId })
        controls.click({ djEffect: "nightcore" }, true)
        assert.deepEqual(messages.map(m => m.fadeMs), [1500, 5000])
        const replay = bindEffectControls([], "legacy")
        assert.equal(replay.select.value, "1500")
        assert.equal(replay.exit.value, "5000")
        assert.equal(bindEffectControls([], "someone-else").exit.value, "1000")
    } finally { controls.deck.writes.reset() }
})

test("transition keeps the outgoing and incoming titles through handoff and releases the snapshot on cancel", () => {
    const deck = makeDeck([])
    const first = deck.currentTrack
    const second = { trackId: "two", length: 10_000 }
    const third = { trackId: "three", length: 10_000 }
    deck.player.queue = [first, second, third]
    deck.player.currentQueuePosition = 0
    deck.transition = { duration: 4, active: true, phase: "out" }
    assert.equal(deck.graphTracks().next, second)
    deck.player.currentTrack = second
    deck.player.currentQueuePosition = 1
    deck.transition.phase = "in"
    assert.equal(deck.graphTracks().current, first)
    assert.equal(deck.graphTracks().next, second)
    deck.transition.active = false
    assert.equal(deck.graphTracks().current, second)
    assert.equal(deck.graphTracks().next, third)
})

test("replacing an exclusive effect respects the longer fade without slowing unrelated changes", () => {
    const messages = []
    const { click, change, exitTime, deck } = bindEffectControls(messages, "swap")
    try {
        change("0")
        exitTime("5000")
        for (const [from, to, time] of [["nightcore", "vaporwave", 5000], ["8d", "rotation", 5000], ["karaoke", "rotation", 0]]) {
            deck.player.filters = [{ tag: from }]
            click({ djEffect: to })
            assert.equal(messages.at(-1).fadeMs, time)
            deck.writes.accept({ requestId: messages.at(-1).requestId })
        }
    } finally { deck.writes.reset() }
})

test("short sequential fades keep the playhead at the handoff until the next playback is confirmed", () => {
    const deck = makeTransitionDeck()
    const first = deck.currentTrack
    const next = { trackId: "two", length: 60_000 }
    deck.player.queue = [first, next]
    const graph = deck.nodes.graph
    deck.receive({ op: "initPlayer", playbackId: "old", mixer: {}, transition: {
        duration: 8, active: true, phase: "out", elapsedMs: 200, phaseDurationMs: 1000, playbackId: "old" } })
    assert.equal(graph.props["--dj-playhead"], "24.44%")
    deck.receive({ op: "updateFilter", transition: {
        duration: 8, active: true, phase: "in", elapsedMs: 350, outDurationMs: 1000, phaseDurationMs: 4000, playbackId: "new" } })
    assert.equal(graph.dataset.phase, "handoff")
    assert.equal(graph.props["--dj-playhead"], "33.33%")
    deck.player.currentTrack = next
    deck.player.currentQueuePosition = 1
    deck.receive({ op: "trackUpdate", playbackId: "new", trackId: "two" })
    assert.equal(graph.dataset.phase, "in")
    assert.equal(graph.props["--dj-playhead"], "37.22%")
})

test("joining between fade-in and trackUpdate keeps the outgoing and incoming titles", () => {
    const deck = makeDeck([])
    const first = deck.currentTrack
    const next = { trackId: "new", length: 60_000 }
    deck.player.queue = [first, next]
    deck.player.currentQueuePosition = 0
    deck.transition = { duration: 2, active: true, phase: "in", playbackId: "new-playback" }
    deck.playbackTrack = first
    deck.playbackToken = "old-playback"
    assert.equal(deck.graphTracks().current, first)
    assert.equal(deck.graphTracks().next, next)
    deck.player.currentTrack = next
    deck.player.currentQueuePosition = 1
    deck.playbackTrack = next
    deck.playbackToken = "new-playback"
    assert.equal(deck.graphTracks().current, first)
    assert.equal(deck.graphTracks().next, next)
})

test("knob translates a sculpted group without losing its contour or editing neighbours", () => {
    const curve = [-0.08, -0.02, 0, 0.02, 0.08, ...Array(10).fill(0.06)]
    const mixer = new dj.mixer({ equalizer: curve })
    assert.deepEqual(Array.from(mixer.changeGroup(0, 0)), curve)
    const raised = mixer.changeGroup(0, 0.07)
    assert.deepEqual(Array.from(raised.slice(0, 5)), [-0.01, 0.05, 0.07, 0.09, 0.15])
    const lower = new dj.mixer({ equalizer: raised }).changeGroup(0, -0.24)
    assert.equal(new dj.mixer({ equalizer: lower }).groupGain(0), -0.24)
    assert.ok(lower[0] >= -0.25 && lower[0] < lower[4])
    assert.deepEqual(Array.from(lower.slice(5)), curve.slice(5))
    assert.ok(new dj.mixer({ equalizer: raised }).changeGroup(0, 1).slice(0, 5).every(g => g === 1))
})

test("EQ response sums parallel sections with their phases, then converts to dB", () => {
    const flat = Array(15).fill(0)
    const level = (hz, gains) => dj.db(gains, dj.weights(hz))
    for (const hz of [20, 25, 1000, 16000, 20000]) assert.equal(level(hz, flat), 0)
    const one = new dj.mixer().changeBand(8, 0.25)
    assert.ok(Math.abs(level(1000, one) - 6.0206) < 0.01)
    assert.ok(level(40, one) < 0.02)
    const cut = new dj.mixer().changeBand(8, -0.25)
    assert.ok(Number.isFinite(level(1000, cut)) && level(1000, cut) < -75)
    const formerBass = [0.18, 0.21, 0.2, 0.15, 0.08, 0.03, ...Array(9).fill(0)]
    assert.ok(Math.abs(level(40, formerBass) - 6.75) < 0.02)
})

test("computed EQ profiles have distinct audible shapes and avoid positive peaks", () => {
    const mixer = new dj.mixer()
    assert.equal(mixer.preset, "flat")
    for (const [name, high, low] of [["bass", 40, 1000], ["voice", 1600, 63], ["vCurve", 40, 1000],
        ["warm", 250, 10000], ["clarity", 4000, 250], ["soft", 250, 6300]]) {
        const gains = mixer.applyPreset(name)
        assert.equal(gains.length, 15)
        assert.ok(gains.every(g => g >= -0.25 && g <= 1))
        assert.equal(new dj.mixer({ equalizer: gains.map(Math.fround) }).preset, name)
        const level = hz => dj.db(gains, dj.weights(hz))
        assert.ok(level(high) - level(low) > 3.5, name)
        for (let i = 0; i <= 512; i++) assert.ok(level(20 * 1000 ** (i / 512)) <= 0.001, name)
    }
})
