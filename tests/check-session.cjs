const assert = require("node:assert/strict")
const vm = require("node:vm")
const code = require("node:fs").readFileSync("src/dashboard/assets/js/websocket.js", "utf8")
const socketPlayer = () => ({
    selectedBot: { id: "test-bot" },
    updateSelectedBot(bot) { this.selectedBot = bot },
    init() { assert.equal(this.selectedBot, null) },
})
const run = async (reason, status, type, expect, codeOverride, activateByFocus = false) => {
    const redirects = [], delays = []
    let focus
    const context = {
        AbortSignal, WebSocket: class {},
        document: { addEventListener() {}, visibilityState: "visible" },
        window: {
            addEventListener(event, handler) { if (event === "focus") focus = handler },
            location: { replace: url => redirects.push(url) },
        },
        updateWarningBar() {},
        setTimeout: (_, delay) => delays.push(delay),
        clearTimeout() {},
        fetch: async () => ({ type, status })
    }
    const Socket = vm.runInNewContext(code + "\nSocket",context)
    const s = new Socket(socketPlayer(), "wss://panel.example.org/ws_user")
    s.connect()
    await s.socket.onclose({code: codeOverride ?? (reason ? 1008 : 1006), reason})
    assert.equal(redirects.length, +expect)
    if(expect) assert.equal(redirects[0], "/")
    assert.equal(delays.length, +(codeOverride !== 4001 && !expect))
    if (codeOverride === 4001) {
        const oldSocket = s.socket
        oldSocket.readyState = 3
        context.WebSocket.CLOSED = 3
        s.reconnect()
        assert.equal(s.socket, oldSocket)
        if (activateByFocus) focus()
        else s.handleVisibilityChange()
        assert.notEqual(s.socket, oldSocket)
    }
}

const tabLifecycle = () => {
    const player = socketPlayer()
    const timeouts = new Map(), intervals = new Map(), warnings = []
    const listeners = {}
    let opened = 0
    const context = {
        WebSocket: class {
            static OPEN = 1
            static CLOSED = 3
            constructor() { opened++; this.readyState = 0 }
            open() { this.readyState = 1; this.onopen() }
            close() { this.readyState = 3 }
        },
        document: {
            visibilityState: "visible",
            addEventListener(event, fn) { listeners[event] = fn },
            removeEventListener(event) { delete listeners[event] },
        },
        window: {
            addEventListener(event, fn) { listeners[event] = fn },
            removeEventListener(event) { delete listeners[event] },
        },
        updateWarningBar(value) { warnings.push(value) },
        setTimeout(fn, delay) { timeouts.set(fn, delay); return fn },
        clearTimeout(fn) { timeouts.delete(fn) },
        setInterval(fn, delay) { intervals.set(fn, delay); return fn },
        clearInterval(fn) { intervals.delete(fn) },
    }
    const Socket = vm.runInNewContext(code + "\nSocket", context)
    const s = new Socket(player, "wss://panel.example.org/ws_user")
    const visibility = (value) => {
        context.document.visibilityState = value
        listeners.visibilitychange()
    }
    const tick = () => {
        for (const fn of Array.from(timeouts.keys())) {
            timeouts.delete(fn)
            fn()
        }
    }
    s.connect()
    const original = s.socket
    original.open()
    return { player, s, original, visibility, tick, intervals, timeouts, warnings, opened: () => opened }
}

const returnToTab = async () => {
    const { player, s, original, visibility, tick, intervals, warnings, opened } = tabLifecycle()
    for (let i = 0; i < 3; i++) {
        visibility("hidden")
        tick()
        assert.equal(s.socket === original, true, "hiding the panel must keep the original socket")
        assert.equal(player.selectedBot?.id, "test-bot")
        visibility("visible")
        assert.equal(opened(), 1)
        assert.equal(intervals.size, 1)
        assert.deepEqual(warnings, [false])
    }
    visibility("hidden")
    original.close()
    await original.onclose({ code: 1006 })
    assert.equal(player.selectedBot, null)
    assert.equal(intervals.size, 0)
    tick()
    assert.equal(opened(), 1)
    visibility("visible")
    visibility("visible")
    assert.equal(opened(), 2)
    s.socket.open()
    assert.deepEqual(warnings, [false, true, false])
    assert.equal(intervals.size, 1)
    s.cleanup()
    assert.equal(intervals.size, 0)
}

const pendingRetry = async () => {
    const { s, original, visibility, tick, opened, timeouts } = tabLifecycle()
    original.close()
    await original.onclose({ code: 1011 })
    assert.deepEqual([...timeouts.values()], [2000])
    visibility("hidden")
    tick()
    assert.equal(opened(), 1, "a hidden tab must not take over a second tab's connection")
    visibility("visible")
    assert.equal(opened(), 2)
    const retry = s.socket
    retry.close()
    await retry.onclose({ code: 1011 })
    assert.equal(timeouts.size, 1)
    s.cleanup()
    tick()
    assert.equal(opened(), 2, "cleanup must cancel the last outstanding retry")
}

;(async () => {
    await run("Dashboard session expired",0,"",true)
    await run("",0,"opaqueredirect",true)
    await run("",200,"basic",false)
    await run("",502,"basic",false)
    await run("Dashboard connection replaced",0,"",false,4001)
    await run("Dashboard connection replaced",0,"",false,4001,true)
    await returnToTab()
    await pendingRetry()
    console.log("WebSocket - 8 testów wygasania i wznawiania OK")
})()
