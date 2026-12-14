const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
const vm = require("node:vm")

const asset = name => `src/dashboard/assets/js/${name}.js`
const scratchSource = fs.existsSync(asset("dj-scratch")) ? fs.readFileSync(asset("dj-scratch"), "utf8") : ""
const source = scratchSource + "\n" + fs.readFileSync(asset("dj-console"), "utf8") + "\nDjConsole"

function audioFixture() {
    const audio = { contexts: [], sources: [], allowResume: true, resumeRequests: [] }
    function parameter() {
        return {
            targets: [],
            value: 1,
            cancelScheduledValues(time) { this.targets = this.targets.filter(target => target[1] < time) },
            setTargetAtTime(...target) { this.targets.push(target) },
        }
    }
    class AudioContext extends EventTarget {
        constructor() {
            super()
            this.currentTime = 1
            this.state = "suspended"
            this.destination = {}
            audio.contexts.push(this)
        }
        resume() {
            if (audio.resumeError) return Promise.reject(audio.resumeError)
            if (audio.deferResume) {
                return new Promise(resolve => audio.resumeRequests.push(() => {
                    this.state = "running"
                    resolve()
                }))
            }
            if (audio.allowResume) this.state = "running"
            return Promise.resolve()
        }
        createGain() {
            return { gain: parameter(), connect(node) { this.output = node }, disconnect() { this.output = null } }
        }
        createBuffer(channels, frames) {
            const samples = new Float32Array(frames)
            return { getChannelData: () => samples }
        }
        createBufferSource() {
            const source = {
                playbackRate: parameter(),
                connect(node) { this.output = node }, disconnect() { this.output = null },
                start() { this.started = true }, stop(time) { this.stopTime = time },
            }
            audio.sources.push(source)
            return source
        }
    }
    return { audio, AudioContext }
}

function deckFixture({ reducedMotion = false, initialVolume = 100, audioSupported = true } = {}) {
    const { audio, AudioContext } = audioFixture()
    const seeks = []
    const listeners = new Map()
    const style = new Map()
    const attributes = new Map()
    const frames = new Map()
    const volumeHandlers = new Map()
    let volume = initialVolume
    let time = 0
    let frameId = 0
    const view = new EventTarget()
    view.performance = { now: () => time }
    view.matchMedia = () => ({ matches: reducedMotion })
    view.requestAnimationFrame = callback => frames.set(++frameId, callback) && frameId
    view.cancelAnimationFrame = id => frames.delete(id)
    const ownerDocument = new EventTarget()
    ownerDocument.defaultView = view
    const menu = new EventTarget()
    ownerDocument.getElementById = id => id === "menu-dj-page" ? menu : null
    const warnings = []
    const record = {
        ownerDocument,
        addEventListener: (type, listener) => listeners.set(type, listener),
        setAttribute: (key, value) => attributes.set(key, value),
        focus() {}, setPointerCapture() {},
        getBoundingClientRect: () => ({ left: 0, top: 0, width: 300, height: 300 }),
        style: { setProperty: (key, value) => style.set(key, value) },
    }
    const DjConsole = vm.runInNewContext(source, {
        AudioContext: audioSupported ? AudioContext : undefined,
        console: { warn: (...warning) => warnings.push(warning) },
        localeTexts: { dj: { scratchUnavailable: "Scratch audio is unavailable." } },
        msToReadableTime: position => `${position} ms`,
        setTimeout() {}, clearTimeout() {},
    })
    const deck = Object.create(DjConsole.prototype)
    deck.player = { guildId: "guild", isConnected: true, isDJ: true, currentPosition: 60_000,
        currentTrack: { trackId: "track", length: 180_000 }, seekTo: value => seeks.push(value),
        volumeBar: { val: () => volume, on: (type, handler) => volumeHandlers.set(type, handler) },
    }
    deck.writes = { discard() {}, reset() {} }
    deck.cues = { updateTrack() {} }
    deck.ready = true
    const issue = { hidden: true }
    deck.nodes = { record, "scrub-time": {}, issue }
    deck.page = new EventTarget()
    deck.bindDeck()
    deck.syncPlayback()
    function advance(nextTime) {
        const elapsed = nextTime - time
        time = nextTime
        for (const context of audio.contexts) context.currentTime += elapsed / 1000
    }
    return {
        deck, audio, seeks, attributes, frames, issue, warnings,
        activate() { menu.dispatchEvent(new Event("click")) },
        blur() { view.dispatchEvent(new Event("blur")) },
        rotation: () => Number.parseFloat(style.get("--dj-scrub")),
        setVolume(value) { volume = value; volumeHandlers.get("input")?.() },
        frame(nextTime) {
            advance(nextTime)
            const callbacks = [...frames.values()]
            frames.clear()
            for (const callback of callbacks) callback(nextTime)
        },
        angle(type, degrees, nextTime, { label = false, pointerId = 1, pointerType = "mouse" } = {}) {
            advance(nextTime)
            const radians = degrees * Math.PI / 180
            listeners.get(type)({
                clientX: 150 + 125 * Math.cos(radians), clientY: 150 + 125 * Math.sin(radians),
                isPrimary: pointerId === 1, button: 0, pointerId, pointerType, timeStamp: nextTime,
                target: { closest: () => label ? {} : null }, preventDefault() {},
            })
        },
    }
}

function lastTarget(param) { return param.targets.at(-1)?.[0] }

test("scratch starts on movement and uses speed and reversed sound for the two directions", () => {
    const { audio, angle, seeks } = deckFixture()
    assert.equal(audio.contexts.length, 0)
    angle("pointerdown", 0, 0)
    assert.equal(audio.sources.length, 0)
    angle("pointermove", 10, 32)
    assert.equal(audio.sources.length, 1, "moving the platter creates an audible voice")
    const forward = audio.sources[0]
    const slower = lastTarget(forward.playbackRate)
    angle("pointermove", 28, 48)
    assert.ok(lastTarget(forward.playbackRate) > slower)
    angle("pointermove", 16, 72)
    const reverse = audio.sources.at(-1)
    assert.notEqual(reverse, forward)
    const samples = forward.buffer.getChannelData(0)
    assert.ok(samples.some(sample => Math.abs(sample) > 0.05))
    assert.deepEqual(reverse.buffer.getChannelData(0), samples.slice().reverse())
    assert.deepEqual(seeks, [])
})

test("holding the platter still and releasing it schedule finite, softened audio stops", () => {
    const { audio, angle } = deckFixture()
    angle("pointerdown", 0, 0)
    angle("pointermove", 12, 24)
    assert.equal(audio.sources.length, 1, "moving the platter creates an audible voice")
    const [source] = audio.sources
    const param = source.output.gain
    const afterMovement = audio.contexts[0].currentTime
    assert.equal(lastTarget(param), 0)
    assert.ok(source.stopTime > afterMovement && source.stopTime < afterMovement + 0.2)
    const idleStop = source.stopTime
    angle("pointermove", 12, 40)
    assert.equal(source.stopTime, idleStop)
    angle("pointerup", 12, 46)
    assert.equal(lastTarget(param), 0)
    assert.ok(source.stopTime > audio.contexts[0].currentTime)
    assert.ok(source.stopTime < idleStop)
    source.onended()
    assert.equal(source.output, null)
})

test("the dashboard volume controls scratch level and zero prevents a voice", () => {
    const { audio, angle, setVolume, seeks } = deckFixture({ initialVolume: 0 })
    angle("pointerdown", 0, 0)
    angle("pointermove", 15, 24)
    assert.equal(audio.sources.length, 0)
    setVolume(25)
    angle("pointermove", 25, 48)
    assert.equal(audio.sources.length, 1, "unmuting enables scratch on the next move")
    const voice = audio.sources[0]
    const level = voice.output.output.gain
    const low = lastTarget(level) ?? level.value
    setVolume(80)
    assert.ok((lastTarget(level) ?? level.value) > low)
    setVolume(0)
    assert.equal(lastTarget(level) ?? level.value, 0)
    angle("pointerup", 25, 64)
    assert.deepEqual(seeks, [61_667])
})

test("the platter coasts a short distance after release without sending an extra seek", () => {
    const { angle, rotation, frame, frames, attributes, seeks } = deckFixture()
    angle("pointerdown", 0, 0)
    angle("pointermove", 45, 28)
    assert.equal(Math.round(rotation()), 45)
    angle("pointerup", 45, 36)
    assert.deepEqual(seeks, [63_000])
    assert.equal(attributes.get("data-dj-spinning"), "false")
    frame(90)
    const first = rotation()
    assert.ok(first > 45 && first < 72, "visual momentum continues briefly from the release point")
    frame(144)
    assert.ok(rotation() > first && rotation() - first < first - 45, "the platter slows down")
    frame(320)
    assert.equal(frames.size, 0)
    assert.equal(attributes.get("data-dj-spinning"), "true")
    assert.deepEqual(seeks, [63_000])
})

test("reduced motion and a long hold prevent visual coasting", () => {
    for (const reducedMotion of [true, false]) {
        const { angle, frames, seeks } = deckFixture({ reducedMotion })
        angle("pointerdown", 0, 0)
        angle("pointermove", 45, 28)
        angle("pointerup", 45, reducedMotion ? 36 : 260)
        assert.equal(frames.size, 0)
        assert.deepEqual(seeks, [63_000])
    }
})

test("the central label keeps its larger seek and does not start scratch", () => {
    const { angle, seeks, audio, frames } = deckFixture()
    angle("pointerdown", 0, 0, { label: true })
    angle("pointermove", 90, 30)
    angle("pointerup", 90, 38)
    assert.deepEqual(seeks, [0])
    assert.equal(audio.sources.length, 0)
    assert.equal(frames.size, 0)
})

test("cancellation, guest access, and playback changes release the platter", () => {
    for (const reason of ["pointercancel", "lostpointercapture", "permission", "track", "stream"]) {
        const { audio, angle, deck, seeks, frames } = deckFixture()
        angle("pointerdown", 0, 0)
        angle("pointermove", 70, 30)
        assert.equal(audio.sources.length, 1, "moving the platter creates an audible voice")
        const [voice] = audio.sources
        const idleStop = voice.stopTime
        if (reason === "permission") {
            deck.player.isDJ = false
            deck.syncPlayback()
        } else if (reason === "track") {
            deck.player.currentTrack = { ...deck.player.currentTrack, trackId: "new" }
            deck.syncPlayback()
        } else if (reason === "stream") {
            deck.player.currentTrack.isStream = true
            deck.syncPlayback()
        } else {
            angle(reason, 70, 34)
        }
        assert.ok(voice.stopTime < idleStop)
        angle("pointerup", 80, 36)
        assert.equal(frames.size, 0)
        assert.deepEqual(seeks, [])
    }
})

test("seek still works when browser sound is unavailable", () => {
    const { activate, angle, issue, seeks, warnings } = deckFixture({ audioSupported: false })
    activate()
    angle("pointerdown", 0, 0)
    assert.equal(issue.hidden, true)
    angle("pointermove", 45, 28)
    assert.equal(issue.hidden, false)
    assert.match(issue.textContent, /^Scratch audio is unavailable\. DJ_SCRATCH_AUDIO_UNAVAILABLE · \S+$/)
    assert.equal(warnings.length, 1)
    assert.ok(issue.textContent.endsWith(warnings[0][1].reference))
    angle("pointerup", 45, 36)
    assert.deepEqual(seeks, [63_000])
})

test("opening the console unlocks the audio without playing a sound", () => {
    const { activate, audio, angle } = deckFixture()
    activate()
    assert.equal(audio.contexts[0]?.state, "running")
    assert.equal(audio.sources.length, 0)
    const touch = { pointerType: "touch" }
    angle("pointerdown", 0, 0, touch)
    angle("pointermove", 45, 28, touch)
    angle("pointerup", 45, 36, touch)
    assert.equal(audio.sources.length, 1)
})

test("a first touch or pen scratch gives a brief local sound if audio unlocks on release", () => {
    for (const pointerType of ["touch", "pen"]) {
        const { audio, angle, seeks } = deckFixture()
        const pointer = { pointerType }
        audio.allowResume = false
        angle("pointerdown", 0, 0, pointer)
        angle("pointermove", 45, 28, pointer)
        assert.equal(audio.sources.length, 0)
        audio.allowResume = true
        angle("pointerup", 45, 36, pointer)
        assert.equal(audio.sources.length, 1, pointerType)
        const now = audio.contexts[0].currentTime
        assert.ok(audio.sources[0].stopTime > now && audio.sources[0].stopTime < now + 0.15)
        assert.deepEqual(seeks, [63_000])
    }
})

test("audio unlocks asynchronously during the release without replaying the drag", async () => {
    const { audio, angle, frame } = deckFixture()
    const touch = { pointerType: "touch" }
    audio.allowResume = false
    angle("pointerdown", 0, 0, touch)
    angle("pointermove", 30, 20, touch)
    angle("pointermove", 55, 32, touch)
    audio.deferResume = true
    angle("pointerup", 55, 40, touch)
    assert.equal(audio.sources.length, 0)
    frame(53)
    audio.resumeRequests.forEach(resolve => resolve())
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(audio.sources.length, 1)
    assert.equal(audio.sources[0].started, true)
})

test("a context interrupted during release discards the queued audio tail", () => {
    const { audio, angle } = deckFixture()
    const touch = { pointerType: "touch" }
    audio.allowResume = false
    angle("pointerdown", 0, 0, touch)
    angle("pointermove", 45, 28, touch)
    audio.allowResume = true
    angle("pointerup", 45, 36, touch)
    const [context] = audio.contexts
    const [source] = audio.sources
    assert.ok(source.stopTime > context.currentTime)
    context.state = "interrupted"
    context.dispatchEvent(new Event("statechange"))
    assert.equal(source.stopTime, context.currentTime)
})

test("audio release stays silent after an invalid scratch, late resume or cancellation", async () => {
    for (const reason of ["tap", "dwell", "muted motion", "late resume", "pointercancel", "permission", "blur", "mute", "new gesture"]) {
        const { audio, angle, blur, deck, frame, setVolume } = deckFixture({ reducedMotion: true })
        const touch = { pointerType: "touch" }
        audio.allowResume = false
        if (reason === "muted motion") setVolume(0)
        angle("pointerdown", 0, 0, touch)
        const degrees = reason === "tap" ? 0 : 45
        angle("pointermove", degrees, 28, touch)
        if (reason === "muted motion") setVolume(100)
        if (reason === "pointercancel") angle("pointercancel", degrees, 33, touch)
        audio.deferResume = true
        const releasedAt = reason === "dwell" ? 260 : 36
        angle("pointerup", degrees, releasedAt, touch)
        if (reason === "permission") {
            deck.player.isDJ = false
            deck.syncPlayback()
        }
        if (reason === "blur") blur()
        if (reason === "mute") {
            setVolume(0)
            setVolume(100)
        }
        if (reason === "new gesture") angle("pointerdown", 45, 47, touch)
        frame(releasedAt + (reason === "late resume" ? 200 : 20))
        audio.resumeRequests.forEach(resolve => resolve())
        await new Promise(resolve => setImmediate(resolve))
        assert.equal(audio.sources.length, 0, reason)
    }
})

test("a Web Audio failure is reported only when a scratch is attempted", async () => {
    const { activate, angle, audio, issue, warnings } = deckFixture()
    audio.resumeError = new Error("Resume failed")
    activate()
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(issue.hidden, true)
    angle("pointerdown", 0, 0)
    angle("pointermove", 45, 28)
    assert.equal(issue.hidden, false)
    assert.match(issue.textContent, /DJ_SCRATCH_AUDIO_UNAVAILABLE · \S+$/)
    assert.equal(warnings.length, 1)
})

test("opening the console before the player is ready unlocks audio silently", () => {
    const { activate, audio, deck } = deckFixture()
    deck.ready = false
    activate()
    assert.equal(audio.contexts[0]?.state, "running")
    assert.equal(audio.sources.length, 0)
})

test("a vinyl deck sends signed hand speed and a release, never seeks or plays a second local sample", () => {
    const { deck, audio, angle, seeks, frame } = deckFixture()
    const commands = []
    deck.vinyl = true
    deck.player.send = data => commands.push(data)
    deck.playbackTrack = deck.currentTrack
    deck.playbackToken = "track-a"
    angle("pointerdown", 0, 0)
    angle("pointermove", 10, 50)
    assert.equal(commands[0].rate, 0)
    assert.equal(commands[1].rate, 1)
    for (let i=1; i<=50; i++) angle("pointermove", 10 + i, 50+i)
    assert.equal(commands.length, 3)
    angle("pointermove", 36, 185)
    assert.ok(commands.at(-1).rate < 0 && commands.at(-1).rate >= -3)
    frame(320)
    assert.equal(commands.at(-1).rate, 0)
    angle("pointerup", 36, 330)
    assert.equal(commands.at(-1).release, true)
    assert.ok(commands.every(c => c.op === "updateScratch" && c.playbackId === "track-a"))
    assert.deepEqual(seeks, [])
    assert.equal(audio.sources.length, 0)
})

test("vinyl stops on lost focus, preserves label seek and never targets a new track", () => {
    const { deck, angle, blur, seeks, frame } = deckFixture()
    const commands = []
    deck.vinyl = true
    deck.player.send = data => commands.push(data)
    deck.playbackTrack = deck.currentTrack
    deck.playbackToken = "old"
    angle("pointerdown", 0, 0)
    angle("pointermove", 80, 10)
    assert.equal(commands[1].rate, 3)
    blur()
    assert.equal(commands.at(-1).release, true)
    frame(200)
    assert.equal(commands.length, 3)
    angle("pointerdown", 0, 240, { label: true })
    angle("pointermove", 35, 285, { label: true })
    angle("pointerup", 35, 295, { label: true })
    assert.equal(seeks.length, 1)
    assert.equal(commands.length, 3)
    angle("pointerdown", 100, 450)
    angle("pointermove", 85, 460)
    deck.playbackToken = "new"
    deck.syncPlayback()
    frame(635)
    assert.ok(commands.every(c => c.playbackId === "old"))
    assert.equal(seeks.length, 1)
})

for (const reason of ["mute", "error", "seek", "leaving the page"]) {
    test("vinyl stops sending gestures on " + reason, () => {
        const { deck, angle, frame, setVolume } = deckFixture()
        const commands = []
        deck.player.send = data => commands.push(data)
        deck.vinyl = true
        deck.playbackTrack = deck.currentTrack
        deck.playbackToken = "current"
        deck.syncPlayback()
        angle("pointerdown", 10, 0)
        angle("pointermove", 40, 15)
        if (reason === "leaving the page") deck.page.dispatchEvent(new Event("dj-leave"))
        if (reason === "mute") setVolume(0)
        if (reason === "seek") deck.seek(10000)
        if (reason === "error") {
            deck.render = () => {}
            deck.receive({op: "errorMsg", msg: "DJ_SCRATCH_UNAVAILABLE (abc)"})
        }
        frame(200)
        assert.equal(deck.gesture, null)
        assert.equal(commands.filter(c => !c.release).length, 2)
        assert.equal(commands.filter(c => c.release).length, reason === "error" ? 0 : 1)
    })
}
