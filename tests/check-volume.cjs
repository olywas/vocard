const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
const vm = require("node:vm")

const source = ["utils", "objects"].map(name =>
    fs.readFileSync(`src/dashboard/assets/js/${name}.js`, "utf8")
).join("\n")

function makeVolumePlayer() {
    const requests = []
    const range = new EventTarget()
    const attributes = new Map([["disabled", "disabled"]])
    const output = { textContent: "—" }
    let value = "0"
    let background = ""
    const bar = {
        val(next) {
            if (next === undefined) return value
            value = String(Math.max(0, Math.min(100, Number(next))))
            return this
        },
        attr(name, next) { attributes.set(name, next); return this },
        removeAttr(name) { attributes.delete(name); return this },
        css(name, next) { if (name === "background") background = next; return this },
        on(event, handler) { range.addEventListener(event, handler); return this },
    }
    const Player = vm.runInNewContext(source + "\nPlayer", {
        Socket: class {
            connect() {}
            addMessageListener() {}
            send(payload) { requests.push([payload.op, payload.volume]) }
        },
        window: { location: { protocol: "http:", host: "localhost" } },
        document: { getElementById: id => id === "volume-value" ? output : null },
        localeTexts: { effects: { tags: {} }, volume: "Set volume to {0}." },
        $: selector => selector === "#volume-bar" ? bar : { html() {}, sortable() {} },
    })
    const player = new Player()
    for (const method of ["updateCurrentQueuePos", "updateSelectedBotView", "updateChannelMemberView", "updateInfo"]) {
        player[method] = () => {}
    }
    player.tm.showToast = () => {}
    return {
        bar, output, attributes, requests,
        receive: payload => player.handleMessage(JSON.stringify(payload)),
        dragTo(next) { bar.val(next); range.dispatchEvent(new Event("input")) },
        commit: () => range.dispatchEvent(new Event("change")),
        background: () => background,
    }
}

const initialState = { op: "initPlayer", users: [], tracks: [], guildId: "123", isDj: true, volume: 67 }

test("the volume shows the server value on entry and after another listener changes it", () => {
    const { receive, bar, output, attributes, background } = makeVolumePlayer()
    receive(initialState)
    assert.equal(output.textContent, "67%")
    assert.equal(bar.val(), "67")
    assert.equal(attributes.get("aria-valuetext"), "67%")
    assert.equal(attributes.has("disabled"), false)

    receive({ op: "updateVolume", volume: 125, requesterId: "234" })
    assert.equal(output.textContent, "125%")
    assert.equal(attributes.get("aria-valuetext"), "125%")
    assert.equal(bar.val(), "100")
    assert.match(background(), /var\(--primary\) 100%/)

    receive({ ...initialState, isDj: false, volume: 0 })
    assert.equal(output.textContent, "0%")
    assert.equal(attributes.has("disabled"), true)
    receive({ op: "playerClose" })
    assert.equal(output.textContent, "—")
    assert.equal(attributes.has("aria-valuetext"), false)
})

test("the volume previews each step and sends one command when committed", () => {
    const { receive, dragTo, commit, output, attributes, requests, background } = makeVolumePlayer()
    receive(initialState)
    dragTo(68)
    assert.equal(output.textContent, "68%")
    assert.equal(attributes.get("aria-valuetext"), "68%")
    assert.match(background(), /var\(--primary\) 68%/)
    dragTo(69)
    assert.equal(output.textContent, "69%")
    assert.deepEqual(requests, [])
    commit()
    assert.deepEqual(requests, [["updateVolume", "69"]])
})
