const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
const vm = require("node:vm")

const timers = new Map()
let seq = 0
const context = {
    setTimeout(fn) { timers.set(++seq, fn); return seq },
    clearTimeout(id) { timers.delete(id) },
    decode(id) { if (id === "broken") throw Error("invalid"); return { uri: id.split("-")[0], trackId: id } },
}
const librarySource = ["utils", "library"].map(name => fs.readFileSync(`src/dashboard/assets/js/${name}.js`, "utf8")).join("\n")
const { DashboardLibrary, MusicRequests, uniqueSongs, libraryPage } = vm.runInNewContext(
    librarySource + "\n;({DashboardLibrary, MusicRequests, uniqueSongs, libraryPage})", context)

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
function makeDocument() {
    const nodes = new Map()
    function element(id) {
        if (!nodes.has(id)) nodes.set(id, {
            id, dataset: {}, hidden: false, children: [], innerHTML: "",
            replaceChildren() {
                this.children = []
                this.innerHTML = ""
            },
            append(child) { this.children.push(child) },
            querySelector(selector) {
                if (selector.startsWith("#")) return element(selector.slice(1))
                if (id === "main-page" && selector === ".recommendation-tracks") {
                    return element("recommendation-tracks")
                }
                return element(id + " " + selector)
            },
            querySelectorAll(selector) {
                if (selector !== "[data-id]") return []
                return Array.from(this.innerHTML.matchAll(/data-id="([^"]+)"/g), ([, id]) => ({ dataset: { id } }))
            },
            get childElementCount() { return this.querySelectorAll("[data-id]").length },
            insertAdjacentHTML(position, html) {
                assert.equal(position, "beforeend")
                this.innerHTML += html
            },
        })
        return nodes.get(id)
    }
    return {getElementById: element, createElement: () => ({})}
}
context.document = makeDocument()
const element = context.document.getElementById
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

const radio = {
    trackId: "radio", source: "http", identifier: "station", uri: "https://radio.example.test/live", isStream: true,
}
const live = {
    ...radio, trackId: "yt-live", source: "youtube", identifier: "live", uri: "https://www.youtube.com/watch?v=live",
}
const youtube = {
    trackId: "yt", source: "youtube", identifier: "video", uri: "https://www.youtube.com/watch?v=video", isStream: false,
}
const youtubeCopy = { ...youtube, trackId: "yt-reencoded" }
const youtubeList = { ...youtube, trackId: "yt-list", uri: "https://www.youtube.com/watch?v=video&list=RDvideo" }
const youtubeMusic = {
    ...youtube, trackId: "yt-music", source: "youtube_music", uri: "https://music.youtube.com/watch?v=video",
}
const soundcloud = {
    trackId: "sc", source: "soundcloud", identifier: "987", uri: "https://soundcloud.com/artist/song", isStream: false,
}
const spotify = {
    trackId: "sp", source: "spotify", identifier: "video", uri: "https://open.spotify.com/track/video", isStream: false,
}
const deezer = {
    trackId: "dz", source: "deezer", identifier: "123", uri: "https://www.deezer.com/track/123", isStream: false,
}
const older = { ...youtube, trackId: "yt-older", identifier: "older", uri: "https://www.youtube.com/watch?v=older" }
const similar = { ...youtube, trackId: "similar", identifier: "similar", uri: "https://www.youtube.com/watch?v=similar" }
const late = { ...youtube, trackId: "late", identifier: "late", uri: "https://www.youtube.com/watch?v=late" }

function recommendations(history) {
    const document = makeDocument()
    const timers = new Map()
    const delays = new Map()
    const sent = []
    const tracks = new Map([radio, live, youtube, youtubeCopy, youtubeList, youtubeMusic, soundcloud, spotify, deezer, older, similar, late]
        .map(track => [track.trackId, track]))
    let timerId = 0
    const { DashboardLibrary } = vm.runInNewContext(librarySource + "\n;({DashboardLibrary})", {
        document,
        $(selector) { return { is: () => selector.includes("#main-page"), length: 1 } },
        changePage() {},
        localeTexts: {
            ipcRateLimited: "Too many requests in the dashboard. Try again in a few seconds.",
            library: { retry: "retry", loading: "loading", recommendationsFailed: "failed", noRecommendations: "empty" },
        },
        maxRecommendationTracks: 150,
        setTimeout(callback, ms) { timers.set(++timerId, callback); delays.set(timerId, ms); return timerId },
        clearTimeout(id) { timers.delete(id); delays.delete(id) },
        decode(id) {
            assert.ok(tracks.has(id), "invalid encoded track")
            return tracks.get(id)
        },
        buildTrackCardHtml(track) { return `<article data-id="${track.trackId}"></article>` },
    })
    const library = new DashboardLibrary({
        selectedBot: {id: "demo"},
        send(message) { sent.push(message) },
        updatePlaylistSelector() {},
        updateInboxList() {},
    })
    const home = document.getElementById("main-page")
    function loadHistory(items) {
        library.loadHistory(true)
        library.receiveHistory({ userId: "listener", data: { history: items, playlist: {}, inbox: [] } })
    }
    loadHistory(history)
    return {
        library, sent, timers, loadHistory,
        runRetry(wait) {
            assert.equal(timers.size, 1)
            const [id, callback] = timers.entries().next().value
            assert.ok(delays.get(id) >= wait && delays.get(id) <= wait + 100)
            callback()
        },
        section: document.getElementById("recommendation-section"),
        recent() { return document.getElementById("history-tracks").querySelectorAll("[data-id]").map(item => item.dataset.id) },
        seeds(page = home.id) {
            return sent.filter(message => message.op === "getRecommendation" && message.callback === page).map(message => message.trackId)
        },
        reply(request, tracks, error) {
            library.receiveRecommendations({ callback: request.callback, requestId: request.requestId, tracks, error })
        },
        results(page = home.id) {
            return document.getElementById(page).querySelector(".recommendation-tracks").querySelectorAll("[data-id]")
                .map(item => item.dataset.id)
        },
        status(page = home.id) { return document.getElementById(page).querySelector(".recommendation-status") },
        retry(page = home.id) {
            const button = this.status(page).children.find(item => item.type === "button")
            assert.ok(button, "retry button must be available")
            button.onclick()
        },
    }
}

test("home recommends the newest song when radio and live streams are more recent", () => {
    const panel = recommendations(["sp", "yt", "yt-live", "radio"])

    assert.deepEqual(panel.recent(), ["radio", "yt-live", "yt", "sp"])
    assert.equal(panel.section.hidden, false)
    assert.deepEqual(panel.seeds(), ["yt"])
})

test("playing the first song after a radio-only history enables home recommendations", () => {
    const panel = recommendations(["radio"])

    assert.equal(panel.section.hidden, true)
    assert.deepEqual(panel.seeds(), [])
    panel.library.remember({ ...youtube, requester: { userId: "listener" } })

    assert.equal(panel.section.hidden, false)
    assert.deepEqual(panel.seeds(), ["yt"])
})

test("home skips unsupported SoundCloud and accepts the YouTube Music source alias", () => {
    const panel = recommendations(["sp", "yt-music", "sc"])

    assert.deepEqual(panel.recent(), ["sc", "yt-music", "sp"])
    assert.deepEqual(panel.seeds(), ["yt-music"])
})

test("an empty response moves home to a different song and cannot overwrite its results later", () => {
    const panel = recommendations(["sp", "yt-reencoded", "yt-music", "yt-list", "broken", "yt"])
    const youtubeRequest = panel.sent.at(-1)

    panel.reply(youtubeRequest, [])
    assert.deepEqual(panel.seeds(), ["yt", "sp"])
    const spotifyRequest = panel.sent.at(-1)
    assert.notEqual(spotifyRequest.requestId, youtubeRequest.requestId)

    panel.reply(youtubeRequest, ["late"])
    assert.deepEqual(panel.results(), [])
    panel.reply(spotifyRequest, ["similar"])
    panel.reply(youtubeRequest, ["late"])
    assert.deepEqual(panel.results(), ["similar"])
    assert.equal(panel.status().hidden, true)
    assert.equal(panel.timers.size, 0)
})

test("a refreshed profile replaces the home seed and ignores the earlier request", () => {
    const panel = recommendations(["sp", "yt"])
    panel.reply(panel.sent.at(-1), [])
    const oldRequest = panel.sent.at(-1)

    panel.loadHistory(["dz", "radio"])
    const refreshedRequest = panel.sent.at(-1)
    assert.equal(refreshedRequest.trackId, "dz")
    panel.reply(oldRequest, ["late"])
    panel.reply(refreshedRequest, ["similar"])

    assert.deepEqual(panel.results(), ["similar"])
    assert.equal(panel.timers.size, 0)
})

test("home regards a reply containing only other links and encodings of the seed as empty", () => {
    const panel = recommendations(["sp", "yt"])

    panel.reply(panel.sent.at(-1), ["yt-reencoded", "yt-list", "yt-music"])

    assert.deepEqual(panel.results(), [])
    assert.deepEqual(panel.seeds(), ["yt", "sp"])
})

test("home tries at most three seeds per run and manual retry continues through history", () => {
    const panel = recommendations(["yt-older", "dz", "sp", "yt"])

    for (let attempt = 0; attempt < 3; attempt++) panel.reply(panel.sent.at(-1), [])
    assert.deepEqual(panel.seeds(), ["yt", "sp", "dz"])
    assert.equal(panel.timers.size, 0)
    assert.equal(panel.status().hidden, false)

    panel.retry()
    assert.deepEqual(panel.seeds(), ["yt", "sp", "dz", "yt-older"])
    panel.reply(panel.sent.at(-1), [])
    assert.equal(panel.timers.size, 0)

    panel.retry()
    assert.deepEqual(panel.seeds(), ["yt", "sp", "dz", "yt-older", "yt"])
})

test("errors stop automatic home requests and retry the failed seed", () => {
    const panel = recommendations(["sp", "yt"])
    const failedRequest = panel.sent.at(-1)

    panel.reply(failedRequest, [], { code: "IPC_RECOMMENDATION_NODE_UNAVAILABLE" })
    assert.deepEqual(panel.seeds(), ["yt"])
    assert.equal(panel.timers.size, 0)
    assert.ok(panel.status().children.some(item => item.textContent === "IPC_RECOMMENDATION_NODE_UNAVAILABLE"))

    panel.retry()
    assert.deepEqual(panel.seeds(), ["yt", "yt"])
    const retryRequest = panel.sent.at(-1)
    panel.reply(failedRequest, ["late"])
    panel.reply(retryRequest, ["similar"])
    assert.deepEqual(panel.results(), ["similar"])
})

test("the dashboard limit preserves the recommendation retry and includes the reference", () => {
    const panel = recommendations(["sp", "yt"])
    const reference = "d".repeat(32)
    panel.reply(panel.sent.at(-1), [], { code: "IPC_REQUEST_RATE_LIMITED", reference })
    assert.equal(panel.status().children[0].textContent, "Too many requests in the dashboard. Try again in a few seconds.")
    assert.equal(panel.status().children[1].textContent, `IPC_REQUEST_RATE_LIMITED · ${reference}`)
    panel.retry()
    assert.deepEqual(panel.seeds(), ["yt", "yt"])
})

const limited = {code: "IPC_REQUEST_RATE_LIMITED", reference: "a".repeat(32), retryAfterMs: 650}

test("a short dashboard limit retries the same song once and ignores late replies while waiting", () => {
    const panel = recommendations(["sp", "yt"])
    const first = panel.sent.at(-1)
    panel.reply(first, [], limited)
    panel.reply(first, ["late"])
    assert.deepEqual(panel.seeds(), ["yt"])
    assert.deepEqual(panel.results(), [])
    assert.equal(panel.status().hidden, true)
    panel.runRetry(650)
    const second = panel.sent.at(-1)
    assert.notEqual(first.requestId, second.requestId)
    assert.deepEqual(panel.seeds(), ["yt", "yt"])
    panel.reply(first, ["late"])
    panel.reply(second, ["similar"])
    assert.deepEqual(panel.results(), ["similar"])
    assert.equal(panel.timers.size, 0)
})

test("a repeated limit leaves manual retry available, with the most recent incident ID", () => {
    const panel = recommendations(["yt"])
    panel.reply(panel.sent.at(-1), [], limited)
    panel.runRetry(650)
    const reference = "f".repeat(32)
    panel.reply(panel.sent.at(-1), [], {...limited, reference})
    assert.equal(panel.timers.size, 0)
    assert.equal(panel.status().children[1].textContent, `IPC_REQUEST_RATE_LIMITED · ${reference}`)
    panel.retry()
    panel.reply(panel.sent.at(-1), ["similar"])
    assert.deepEqual(panel.results(), ["similar"])
})

test("a profile refresh or lost connection prevents stale recommendation retries", () => {
    const panel = recommendations(["yt"])
    panel.reply(panel.sent.at(-1), [], limited)
    const stale = [...panel.timers.values()][0]
    assert.equal(typeof stale, "function")
    panel.loadHistory(["sp"])
    stale()
    assert.deepEqual(panel.seeds(), ["yt", "sp"])
    panel.reply(panel.sent.at(-1), [], limited)
    panel.library.player.selectedBot = null
    panel.runRetry(650)
    assert.deepEqual(panel.seeds(), ["yt", "sp"])
    assert.equal(panel.timers.size, 0)
})

test("initial profile recovery uses a fresh numeric ID and preserves the user's history", () => {
    const panel = recommendations([])
    panel.library.loadHistory(true)
    panel.library.receiveHistory({error: {...limited, retryAfterMs: 400}})
    panel.library.receiveHistory({data: {history: ["late"]}})
    assert.deepEqual(panel.sent, [])
    panel.runRetry(400)
    assert.equal(panel.sent.length, 1)
    const retry = panel.sent[0]
    assert.equal(retry.op, "initUser")
    assert.ok(Number.isInteger(retry.requestId))
    panel.library.receiveHistory({userId: "listener", requestId: retry.requestId, data: {history: ["yt"]}})
    assert.deepEqual(panel.recent(), ["yt"])
    assert.deepEqual(panel.seeds(), ["yt"])
})

test("invalid retry hints and unrelated errors never schedule background work", () => {
    for (const error of [0, -1, 1500, 0.1, "500", null].map(retryAfterMs => ({...limited, retryAfterMs}))
        .concat([{...limited, code: "IPC_RECOMMENDATION_INTERRUPTED"}])) {
        const panel = recommendations(["yt"])
        panel.reply(panel.sent.at(-1), [], error)
        assert.equal(panel.status().hidden, false)
        assert.equal(panel.timers.size, 0)
    }
})

test("a separate track page uses its selected song and stays independent of home", () => {
    const panel = recommendations(["sp", "yt"])
    const homeRequest = panel.sent.at(-1)
    const page = panel.library.nextTrackPage()
    panel.library.recommend(page, "dz")
    const pageRequest = panel.sent.at(-1)

    panel.reply(pageRequest, [])
    assert.deepEqual(panel.seeds(page), ["dz"])
    assert.deepEqual(panel.seeds(), ["yt"])
    panel.retry(page)
    assert.deepEqual(panel.seeds(page), ["dz", "dz"])
    const pageRetry = panel.sent.at(-1)
    panel.reply(pageRequest, ["late"])
    panel.reply(homeRequest, [])
    assert.deepEqual(panel.seeds(), ["yt", "sp"])
    panel.reply(panel.sent.at(-1), ["similar"])
    panel.reply(pageRetry, ["yt-older"])
    assert.deepEqual(panel.results(), ["similar"])
    assert.deepEqual(panel.results(page), ["yt-older"])
})
