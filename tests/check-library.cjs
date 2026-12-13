const assert = require("node:assert/strict")
const fs = require("node:fs")
const vm = require("node:vm")

const timers = new Map()
let seq = 0
const context = {
    setTimeout(fn) { timers.set(++seq, fn); return seq },
    clearTimeout(id) { timers.delete(id) },
    decode(id) { if (id === "broken") throw Error("invalid"); return { uri: id.split("-")[0], trackId: id } },
}
const { DashboardLibrary, MusicRequests, uniqueSongs, libraryPage } = vm.runInNewContext(
    fs.readFileSync("src/dashboard/assets/js/library.js", "utf8") + "\n;({DashboardLibrary, MusicRequests, uniqueSongs, libraryPage})", context)

assert.equal(libraryPage("main-page", "empty"), "no-history-found")
assert.equal(libraryPage("main-page", "ready"), "main-page")
assert.equal(libraryPage("main-page", "error"), "main-page")
assert.equal(libraryPage("explore-page", "empty"), "explore-page")
assert.deepEqual(Array.from(uniqueSongs(["a", "broken", "b", "a-copy", null]), t => t.trackId), ["a","b"])
assert.equal(uniqueSongs(["a", "a-copy"], new Set(["a"])).length, 0)
assert.equal(uniqueSongs(undefined).length, 0)

const loads = new MusicRequests()
const expired = []
const first = loads.begin("main-page", () => expired.push("first"))
assert.ok(Number.isInteger(first))
assert.equal(loads.begin("main-page", () => expired.push("duplicate")), null)
const chart = loads.begin("poland-top-tracks", () => expired.push("chart"))
assert.equal(loads.finish("poland-top-tracks", first), false)
assert.equal(loads.finish("poland-top-tracks", chart), true)
assert.equal(timers.size, 1)
for (const callback of [...timers.values()]) callback()
assert.deepEqual(expired, ["first"])
const retry = loads.begin("main-page", () => expired.push("retry"))
assert.notEqual(first, retry)
assert.equal(loads.finish("main-page", first), false)
assert.equal(loads.finish("main-page", retry), true)
loads.begin("profile", () => expired.push("profile"), true)
assert.equal(loads.finish("profile", undefined), true)
assert.equal(timers.size, 0)
const nodes = new Map()
function element(id) {
    if (!nodes.has(id)) nodes.set(id, {
        id, dataset: {}, hidden: false, children: [],
        replaceChildren() { this.children = [] },
        append(child) { this.children.push(child) },
        querySelector(selector) { return element(id + " " + selector) },
        querySelectorAll() { return [] },
    })
    return nodes.get(id)
}
context.document = {getElementById: element, createElement: () => ({})}
context.localeTexts = {library: {loading: "loading", retry: "retry", recommendationsFailed: "failed", chartFailed: "failed"}}
const messages = []
const library = new DashboardLibrary({ send(msg) { messages.push(msg) } })
library.explore()
const firstPage = library.nextTrackPage()
library.recommend(firstPage, "song-1")
const nextPage = library.nextTrackPage()
assert.notEqual(firstPage, nextPage)
library.recommend(nextPage, "song-2")
library.loadHistory(true)
assert.equal(element("chart-status").children.at(-1).textContent, "retry")
assert.equal(element(nextPage + " .loader").hidden, true)
assert.equal(element(nextPage + " .recommendation-status").children.at(-1).textContent, "retry")
element(nextPage + " .recommendation-status").children.at(-1).onclick()
assert.equal(messages.at(-1).trackId, "song-2")
library.receiveRecommendations({...messages[1], tracks: ["stale"]})
assert.equal(library.requests.active.get(nextPage).id, messages.at(-1).requestId)
assert.equal(element(nextPage + " .loader").hidden, false)
library.requests.cancel("profile")
library.requests.cancel(nextPage)
assert.equal(timers.size, 0)
console.log("Home routing, invalid history, separate chart, timeouts and stale replies OK")
