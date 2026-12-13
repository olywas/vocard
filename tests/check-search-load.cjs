const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const { test } = require("node:test")
const vm = require("node:vm")

const source = fs.readFileSync(path.join(__dirname, "../src/dashboard/assets/js/search.js"), "utf8")

function dashboard(t) {
    t.mock.timers.enable({ apis: ["setTimeout", "Date"] })
    const requests = []
    const input = Object.assign(new EventTarget(), { value: "", focus() {} })
    const submit = new EventTarget()
    const rows = []
    const elements = {
        "search-query": input, "search-submit": submit, "search-close": new EventTarget(),
        "search-message": {}, "result-count": {}, "add-all-tracks-btn": {},
        "search-result-tracks": {
            replaceChildren() { rows.length = 0 },
            insertAdjacentHTML(position, html) { rows.push(html) },
        },
    }
    const view = { show() {}, hide() {}, css() {} }
    const player = { socket: { socket: { readyState: 1 } }, selectedBot: { id: "bot-a" }, send: data => requests.push(data) }
    const query = value => {
        input.value = value
        input.dispatchEvent(new Event("input"))
    }
    const enter = () => input.dispatchEvent(Object.assign(new Event("keydown"), { key: "Enter" }))
    const DashboardSearch = vm.runInNewContext(source + "\nDashboardSearch", {
        document: Object.assign(new EventTarget(), { getElementById: id => elements[id] }),
        WebSocket: { OPEN: 1 },
        $: () => view,
        setTimeout: (...args) => setTimeout(...args),
        clearTimeout: id => clearTimeout(id),
        performance: { now: () => Date.now() },
        localeTexts: {
            search: { results: "Results", loading: "Searching", empty: "No tracks", errors: { SEARCH_TIMEOUT: "Retry" } },
            resultsFoundCount: "Found",
        },
        decode: title => ({ title, author: "Artist", source: "youtube", length: 60_000 }),
        escapeHtml: value => value,
        formatString: (template, ...values) => values.join(": "),
        imageUrl: (url, fallback) => url || fallback,
        msToReadableTime: () => "1:00",
    })
    const search = new DashboardSearch(player)
    const result = (data = {}, requestId = requests.at(-1).requestId) =>
        search.receive({ requestId, tracks: [], errors: {}, ...data })
    return { player, requests, query, enter, submit: () => submit.dispatchEvent(new Event("click")), rows, result }
}

test("auto-suggest sends only the settled GTA 6 query across ordinary typing pauses", t => {
    const { requests, query } = dashboard(t)
    query("gt")
    t.mock.timers.tick(850)
    query("gta")
    t.mock.timers.tick(600)
    query("gta 6")
    t.mock.timers.tick(850)
    t.diagnostic("Dashboard getTracks calls: " + JSON.stringify(requests.map(request => request.query)))
    assert.deepEqual(requests.map(({ query, source }) => ({ query, source })), [{ query: "gta 6", source: "both" }])
})

test("Enter and click send one query while the matching automatic search has partial results", t => {
    const { requests, query, enter, submit, rows, result } = dashboard(t)
    query("gta 6")
    t.mock.timers.tick(850)
    result({ tracks: ["Partial"], partial: true })
    enter()
    query("gta 6 ")
    submit()
    t.mock.timers.tick(850)
    t.diagnostic("Dashboard getTracks calls: " + requests.length)
    assert.equal(requests.length, 1)
    assert.equal(rows.length, 1)
    result({ tracks: ["Partial", "Remaining"] })
    assert.equal(rows.length, 2)
})

test("a recent successful result stays visible when submitted again and can be refreshed later", t => {
    const { requests, query, enter, rows, result } = dashboard(t)
    query("gta 6")
    enter()
    result({ tracks: ["Result"] })
    enter()
    t.diagnostic("Dashboard getTracks calls immediately after a result: " + requests.length)
    assert.equal(requests.length, 1)
    assert.equal(rows.length, 1)
    t.mock.timers.tick(10_000)
    enter()
    assert.equal(requests.length, 2)
})

test("Enter immediately sends short text and a pasted link verbatim", t => {
    const { requests, query, enter } = dashboard(t)
    query("U2")
    enter()
    assert.equal(requests[0].query, "U2")
    query("https://open.spotify.com/track/1testTrack?si=Test")
    enter()
    assert.equal(requests[1].query, "https://open.spotify.com/track/1testTrack?si=Test")
    t.mock.timers.tick(850)
    assert.equal(requests.length, 2)
})

test("new socket or bot sends a fresh query and ignores a replaced request", t => {
    const { player, requests, query, enter, rows, result } = dashboard(t)
    query("gta 6")
    enter()
    player.socket.socket = { readyState: 1 }
    result({ tracks: ["Old socket"] })
    assert.equal(rows.length, 0)
    enter()
    result({ tracks: ["New socket"] })
    player.selectedBot = { id: "bot-b" }
    enter()
    assert.equal(requests.length, 3)
    result({ tracks: ["Old bot"] }, requests[1].requestId)
    assert.equal(rows.length, 0)
    result({ tracks: ["New bot"] })
    assert.equal(rows.length, 1)
})

test("a failed, empty, or timed-out result can be retried immediately", t => {
    const { requests, query, enter, result } = dashboard(t)
    query("gta 6")
    enter()
    result({ errors: { youtube: "SEARCH_TIMEOUT" } })
    enter()
    result()
    enter()
    t.mock.timers.tick(25_000)
    enter()
    assert.equal(requests.length, 4)
})
