const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
const vm = require("node:vm")

const source = fs.readFileSync("src/dashboard/assets/js/dj-console.js", "utf8")
const stored = new Map()
const { DjConsole, DjMixer, DjWrites, DjCues, DjEqResponse } = vm.runInNewContext(`${source}
    ;({ DjConsole, DjMixer, DjWrites, DjCues, DjEqResponse: typeof DjEqResponse === "undefined" ? null : DjEqResponse })`, {
    CustomEvent: class { constructor(type, options) { this.detail = options.detail } },
    setTimeout() {},
    clearTimeout() {},
    preferences: { getItem: key => stored.get(key), setItem: (key, value) => stored.set(key, value) },
    localeTexts: { dj: { semitones: "st", effectImmediate: "Immediate" }, effects: { tags: {} } },
})

class Control {
    attributes = new Map()
    listeners = new Map()
    captures = new Set()
    css = new Map()
    classes = new Set()
    dataset = {}
    classList = {
        contains: key => this.classes.has(key),
        toggle: (key, set) => set ? this.classes.add(key) : this.classes.delete(key),
    }
    style = { setProperty: (key, value) => this.css.set(key, value) }

    addEventListener(type, handler) {
        if (!this.listeners.has(type)) this.listeners.set(type, [])
        this.listeners.get(type).push(handler)
    }

    setAttribute(key, value) { this.attributes.set(key, String(value)) }
    focus() {}
    setPointerCapture(id) { this.captures.add(id) }
    hasPointerCapture(id) { return this.captures.has(id) }
    releasePointerCapture(id) { this.captures.delete(id) }
    getBoundingClientRect() { return { left: 0, top: 0, width: 80, height: 80 } }

    emit(type, fields = {}) {
        const event = {
            button: 0, pointerId: 1, isPrimary: true, clientX: 40, clientY: 40, target: this,
            preventDefault() { this.defaultPrevented = true },
            stopPropagation() {},
            ...fields,
        }
        for (const listener of this.listeners.get(type) ?? []) listener(event)
        return event
    }
}

function makeConsole({ initial = {}, user } = {}) {
    const messages = []
    const page = new Control()
    page.dataset.djUser = user
    const nodes = {
        speed: new Control(),
        pitch: new Control(),
        "reset-eq": new Control(),
        "eq-preset": new Control(),
        "eq-mode": new Control(),
        bands: new Control(),
        knobs: new Control(),
        duration: new Control(),
        record: new Control(),
        "transition-enabled": new Control(),
        "effect-fade-time": new Control(),
        "effect-exit-time": new Control(),
        "effect-fade-time-value": new Control(),
        "effect-exit-time-value": new Control(),
        "speed-fade-time": new Control(),
        "speed-fade-time-value": new Control(),
        "pitch-fade-time": new Control(),
        "pitch-fade-time-value": new Control(),
    }
    const bands = Array.from({ length: 15 }, (_, index) => {
        const input = new Control()
        input.dataset.djBand = String(index)
        return input
    })
    const knobs = Array.from({ length: 3 }, (_, index) => {
        const input = new Control()
        const face = new Control()
        const output = new Control()
        input.dataset.djKnob = String(index)
        input.nextElementSibling = face
        input.parentElement = { style: new Control().style, querySelector: selector => selector === "output" ? output : face }
        return input
    })
    const step = new Control()
    step.dataset = { djStep: "1", djField: "speed" }
    const panel = Object.assign(Object.create(DjConsole.prototype), {
        page, nodes, bands, knobs, steps: [step], ready: true, cues: new DjCues(),
        player: { guildId: "guild", isConnected: true, isDJ: true },
        mixer: new DjMixer(initial),
        tempoNumber: new Intl.NumberFormat("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 }),
        effectTimeNumber: new Intl.NumberFormat("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 }),
        showIssue() {},
        render() {
            this.syncPlayback()
            this.renderTuning()
            this.renderEq()
        },
    })
    panel.writes = new DjWrites(message => messages.push(message), () => panel.render(), () => {}, () => panel.canControl)
    panel.bind()
    panel.render()
    return { panel, page, nodes, bands, knobs, step, messages }
}

test("the tempo number previews right and left and sends only the released value", () => {
    const { nodes: { speed }, messages } = makeConsole()
    assert.ok(speed.emit("pointerdown").defaultPrevented)
    speed.emit("pointermove", { clientX: 120 })
    assert.equal(speed.textContent, "1.10×")
    assert.equal(speed.attributes.get("aria-valuenow"), "1.1")
    speed.emit("pointermove", { clientX: 0, clientY: 80 })
    assert.equal(speed.textContent, "0.95×")
    assert.equal(messages.length, 0)
    speed.emit("pointerup", { clientX: 16 })
    speed.emit("lostpointercapture")
    assert.equal(messages.length, 1)
    assert.equal(messages[0].speed, 0.97)
    assert.equal(speed.textContent, "0.97×")
})

test("the pitch number accepts a touch drag and stays within the semitone range", () => {
    const { nodes: { pitch }, messages } = makeConsole()
    pitch.emit("pointerdown", { pointerType: "touch" })
    pitch.emit("pointermove", { pointerType: "touch", clientX: 76 })
    assert.equal(pitch.textContent, "+3 st")
    assert.equal(pitch.attributes.get("aria-valuenow"), "3")
    assert.equal(messages.length, 0)
    pitch.emit("pointerup", { pointerType: "touch", clientX: 400 })
    assert.equal(messages.length, 1)
    assert.equal(messages[0].pitch, 2)
    assert.equal(pitch.textContent, "+12 st")
})

test("a stationary click, a vertical number drag, and right click never submit", () => {
    const { nodes: { speed }, messages } = makeConsole()
    speed.emit("pointerdown")
    speed.emit("pointerup")
    speed.emit("pointerdown")
    speed.emit("pointermove", { clientY: 100 })
    speed.emit("pointerup", { clientY: 100 })
    speed.emit("pointerdown", { button: 2 })
    speed.emit("pointermove", { clientX: 100 })
    speed.emit("pointerup", { clientX: 100 })
    assert.equal(speed.textContent, "1.00×")
    assert.deepEqual(messages, [])
})

test("pointer cancellation, Escape, and capture loss restore the saved number", () => {
    const { nodes: { speed }, messages } = makeConsole()
    for (const type of ["pointercancel", "keydown", "lostpointercapture"]) {
        speed.emit("pointerdown")
        speed.emit("pointermove", { clientX: 120 })
        assert.equal(speed.textContent, "1.10×")
        speed.emit(type, { key: "Escape" })
        assert.equal(speed.textContent, "1.00×")
        assert.equal(speed.hasPointerCapture(1), false)
        speed.emit("pointerup", { clientX: 120 })
    }
    assert.deepEqual(messages, [])
})

test("the value can be changed by keyboard and the plus button still works", () => {
    const { panel, page, nodes: { pitch }, step, messages } = makeConsole()
    assert.ok(pitch.emit("keydown", { key: "ArrowLeft" }).defaultPrevented)
    assert.equal(pitch.textContent, "-1 st")
    assert.ok(Math.abs(messages[0].pitch - 0.9438743) < 0.000001)
    panel.writes.accept({ requestId: messages[0].requestId })
    page.emit("click", { target: { closest: () => step } })
    assert.equal(messages[1].speed, 1.01)
})

test("tempo and pitch have independent fade times and include them in changes", () => {
    const { panel, page, nodes, step, messages } = makeConsole({ user: "dj-local" })
    const speedTime = nodes["speed-fade-time"]
    const pitchTime = nodes["pitch-fade-time"]
    assert.equal(speedTime.value, "1000")
    assert.equal(pitchTime.value, "1000")
    speedTime.value = "0"
    speedTime.emit("change")
    pitchTime.value = "2340"
    pitchTime.emit("input")
    assert.equal(nodes["pitch-fade-time-value"].textContent, "2.34 s")
    pitchTime.emit("change")
    assert.equal(messages.length, 0)
    page.emit("click", { target: { closest: () => step } })
    nodes.pitch.emit("pointerdown")
    nodes.pitch.emit("pointermove", { clientX: 75 })
    nodes.pitch.emit("pointerup", { clientX: 76 })
    assert.equal(messages.length, 1)
    assert.equal(messages[0].speedFadeMs, 0)
    assert.equal(messages[0].pitchFadeMs, undefined)
    panel.writes.accept({ requestId: messages[0].requestId })
    assert.equal(messages.length, 2)
    assert.equal(messages[1].pitchFadeMs, 2340)
    assert.equal(messages[1].speedFadeMs, undefined)
    assert.equal(speedTime.attributes.get("aria-valuetext"), "0.00 s · Immediate")
    const reopened = makeConsole({ user: "dj-local" }).nodes
    assert.equal(reopened["speed-fade-time"].value, "0")
    assert.equal(reopened["pitch-fade-time"].value, "2340")
    assert.equal(reopened["effect-fade-time"].value, "1000")
    assert.equal(makeConsole({ user: "different-dj" }).nodes["pitch-fade-time"].value, "1000")
})

test("a clockwise knob drag moves the visible needle and changes five bands once", () => {
    const { bands, knobs: [bass], messages } = makeConsole()
    assert.ok(bass.emit("pointerdown", { clientY: 5 }).defaultPrevented)
    bass.emit("pointermove", { clientX: 75 })
    assert.ok(parseFloat(bass.nextElementSibling.css.get("--dj-gain-angle")) > 75)
    assert.equal(bass.attributes.get("aria-valuetext"), "+67%")
    assert.equal(Number(bands[0].value), 67)
    assert.equal(Number(bands[5].value), 0)
    assert.equal(messages.length, 0)
    bass.emit("pointerup", { clientX: 75 })
    assert.equal(messages.length, 1)
    assert.deepEqual(Array.from(messages[0].equalizer), [...Array(5).fill(0.67), ...Array(10).fill(0)])
})

test("the center of a knob adjusts linearly and Escape restores differing band values", () => {
    const { bands, knobs: [, mid], messages } = makeConsole({ initial: { equalizer: [...Array(5).fill(0), 0.15] } })
    mid.emit("pointerdown", { pointerType: "touch" })
    mid.emit("pointermove", { pointerType: "touch", clientY: 0 })
    assert.ok(Number(bands[6].value) > 3)
    assert.ok(parseFloat(mid.nextElementSibling.css.get("--dj-gain-angle")) > 4)
    mid.emit("keydown", { key: "Escape" })
    assert.equal(Number(bands[5].value), 15)
    assert.equal(Number(bands[6].value), 0)
    assert.deepEqual(messages, [])
})

test("turning counterclockwise through the angle boundary lowers the knob without a jump", () => {
    const { knobs: [, , treble], messages } = makeConsole()
    treble.emit("pointerdown", { clientX: 5, clientY: 34 })
    treble.emit("pointermove", { clientX: 5, clientY: 46 })
    assert.ok(Number(treble.value) < 0 && Number(treble.value) > -25)
    treble.emit("pointerup", { clientX: 5, clientY: 46 })
    assert.equal(messages.length, 1)
    assert.ok(messages[0].equalizer[14] < 0)
})

test("a mixer gesture leaves independent EQ edits from another DJ intact", () => {
    const { panel, knobs: [bass], messages } = makeConsole()
    bass.emit("pointerdown", { clientY: 5 })
    bass.emit("pointermove", { clientX: 75 })
    panel.mixer = new DjMixer({ equalizer: [...Array(12).fill(0), 0.11] })
    panel.render()
    bass.emit("pointerup", { clientX: 75 })
    assert.equal(messages.length, 1)
    assert.equal(messages[0].equalizer[0], 0.67)
    assert.equal(messages[0].equalizer[12], 0.11)
})

test("native range events still adjust a single band or the whole group", () => {
    const { panel, bands, knobs: [bass], messages } = makeConsole()
    bands[6].value = 30
    bands[6].emit("input")
    assert.equal(bands[6].attributes.get("aria-valuetext"), "+30%")
    assert.equal(messages.length, 0)
    bands[6].emit("change")
    assert.deepEqual(Array.from(messages[0].equalizer), [...Array(6).fill(0), 0.3, ...Array(8).fill(0)])
    panel.mixer = new DjMixer({ equalizer: messages[0].equalizer })
    panel.writes.accept({ requestId: messages[0].requestId })

    bass.value = -40
    bass.emit("input")
    assert.equal(bass.attributes.get("aria-valuetext"), "-10%")
    bass.emit("change")
    assert.deepEqual(Array.from(messages[1].equalizer), [...Array(5).fill(-0.1), 0, 0.3, ...Array(8).fill(0)])
})

test("layout editing blocks pointer adjustments and loss of DJ access cancels an active drag", () => {
    const { panel, page, nodes: { speed }, knobs: [bass], messages } = makeConsole()
    page.classes.add("is-dj-editing")
    speed.emit("pointerdown")
    speed.emit("pointerup", { clientX: 120 })
    bass.emit("pointerdown", { clientY: 5 })
    bass.emit("pointerup", { clientX: 75 })
    assert.equal(speed.textContent, "1.00×")
    assert.deepEqual(messages, [])

    page.classes.delete("is-dj-editing")
    speed.emit("pointerdown")
    speed.emit("pointermove", { clientX: 120 })
    assert.equal(speed.textContent, "1.10×")
    panel.player.isDJ = false
    panel.render()
    speed.emit("pointerup", { clientX: 120 })
    assert.equal(speed.textContent, "1.00×")
    assert.equal(speed.attributes.get("aria-disabled"), "true")
    assert.equal(speed.hasPointerCapture(1), false)
    assert.deepEqual(messages, [])
})

test("frequency graph traces the active band, keeps the stored curve on cancel and skips redundant draws", () => {
    const { panel, nodes, page, bands, messages } = makeConsole()
    for (const id of ["eq-chart", "eq-area", "eq-line", "eq-upper", "eq-lower", "eq-cursor", "eq-readout", "eq-hot"]) {
        nodes[id] = new Control()
    }
    const draws = []
    page.dispatchEvent = event => draws.push(event.detail)
    panel.response = new DjEqResponse(page, nodes, bands, "en")
    panel.renderEq()
    const original = nodes["eq-line"].attributes.get("d")
    assert.match(original, /^M0 50/)
    panel.renderEq()
    assert.equal(draws.length, 1)
    bands[8].emit("focus")
    bands[8].value = 25
    bands[8].emit("input")
    assert.equal(nodes["eq-hot"].hidden, false)
    assert.equal(nodes["eq-cursor"].hidden, false)
    assert.match(nodes["eq-readout"].textContent, /1 kHz.*\+6.0 dB/)
    assert.notEqual(nodes["eq-line"].attributes.get("d"), original)
    assert.equal(draws.at(-1)[8], 0.25)
    bands[8].emit("pointercancel")
    assert.equal(nodes["eq-line"].attributes.get("d"), original)
    assert.equal(nodes["eq-hot"].hidden, true)
    assert.equal(draws.at(-1)[8], 0)
    assert.equal(messages.length, 0)

    // A very narrow notch falls between chart points. Bound the caption at
    // the visible floor, but still calculate the cursor at the requested Hz.
    panel.response.inspect(null)
    panel.response.update([0, -.2, -.2, -.07, -.07, -.2, -.12, -.07, -.2, -.07, 0, .25, .25, 0, .12])
    assert.match(nodes["eq-readout"].textContent, /^≤−20 dB/)
    panel.response.inspect(248.019)
    assert.match(nodes["eq-readout"].textContent, /248 Hz.*-6[78]/)
})

test("a negative fine adjustment is visible and resetting after a preset sends a true flat EQ", () => {
    const { nodes, bands, messages } = makeConsole()
    bands[0].value = -1
    bands[0].emit("input")
    assert.equal(bands[0].attributes.get("aria-valuetext"), "-0.25%")
    bands[0].emit("pointercancel")
    nodes["eq-preset"].value = "clarity"
    nodes["eq-preset"].emit("change")
    assert.equal(messages[0].equalizer.length, 15)
    assert.equal(nodes["eq-preset"].value, "clarity")
    nodes["eq-preset"].value = "flat"
    nodes["eq-preset"].emit("change")
    assert.equal(nodes["eq-preset"].value, "flat")
    assert.ok(bands.every(band => Number(band.value) === 0))
})

test("releasing a knob at its limit and turning it back restores the original curve", () => {
    const initial = new DjMixer().applyPreset("voice")
    const { panel, nodes, knobs: [bass], messages } = makeConsole({ initial: { equalizer: initial } })
    const start = Number(bass.value)
    const change = value => {
        bass.value = value
        bass.emit("input")
        bass.emit("change")
        panel.mixer = new DjMixer({ equalizer: messages.at(-1).equalizer.map(Math.fround) })
        panel.writes.accept({ requestId: messages.at(-1).requestId })
    }
    for (const limit of [-100, 100, -90]) {
        change(limit)
        change(start)
        assert.deepEqual(Array.from(messages.at(-1).equalizer.slice(0, 5)), Array.from(initial.slice(0, 5)))
        assert.equal(nodes["eq-preset"].value, "voice")
    }
    change(100)
    panel.mixer = new DjMixer({ equalizer: [0.03, 0, 0, 0, 0] })
    panel.render()
    change(10)
    const bassGains = messages.at(-1).equalizer
    assert.ok(Math.abs(bassGains[0] - bassGains[1] - 0.03) < 1e-6)
})
