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

const returnToTab = async () => {
    let hideTimer
    const player = socketPlayer()
    const context = {
        WebSocket: class { close() {} },
        document: { addEventListener() {}, visibilityState: "visible" },
        window: { addEventListener() {} },
        updateWarningBar() {}, clearTimeout() {},
        setTimeout(callback, delay) {
            assert.equal(delay, 30_000)
            hideTimer = callback
        },
    }
    const Socket = vm.runInNewContext(code + "\nSocket", context)
    const s = new Socket(player, "wss://panel.example.org/ws_user")
    s.connect()
    const originalSocket = s.socket
    context.document.visibilityState = "hidden"
    s.handleVisibilityChange()
    hideTimer()
    context.document.visibilityState = "visible"
    s.handleVisibilityChange()
    assert.notEqual(s.socket, originalSocket)
    assert.equal(player.selectedBot, null)
    await originalSocket.onclose({ code: 1000 })
}

;(async () => {
    await run("Dashboard session expired",0,"",true)
    await run("",0,"opaqueredirect",true)
    await run("",200,"basic",false)
    await run("",502,"basic",false)
    await run("Dashboard connection replaced",0,"",false,4001)
    await run("Dashboard connection replaced",0,"",false,4001,true)
    await returnToTab()
    console.log("WebSocket - 7 testów wygasania i wznawiania OK")
})()
