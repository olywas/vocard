const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
const vm = require("node:vm")

const dashboardTemplate = fs.readFileSync("src/dashboard/templates/index.html", "utf8")
const importActions = dashboardTemplate.match(/<div class="footer spotify-import-actions">([\s\S]*?)<\/div>/)
assert.deepEqual(Array.from(importActions[1].matchAll(/id="spotify-import-([^"]+)"/g), match => match[1]),
    ["queue-selected", "queue-all", "save", "cancel"])
const startupScript = dashboardTemplate.match(/<script[^>]+id="dashboard-startup"[^>]*>([\s\S]*?)<\/script>/)
assert.ok(startupScript, "startup recovery must run independently of the application bundle")
for (const ready of [true, false]) {
    const window = new EventTarget()
    const failure = { hidden: true }
    const spinner = { hidden: false }
    let removed = false
    let watchdog
    const reports = []
    const loader = {
        dataset: { reference: "a".repeat(32) },
        querySelector: selector => ({ ".loader": spinner, ".startup-error": failure })[selector],
        remove() { removed = true },
    }
    vm.runInNewContext(startupScript[1], {
        document: { getElementById: () => loader }, window,
        async fetch(path, options) { reports.push([path, options.headers["X-Vocard-Reference"]]) },
        setTimeout(callback) { watchdog = callback; return 1 },
        clearTimeout() { watchdog = undefined },
    })
    if (ready) {
        window.dispatchEvent(new Event("vocard:dashboard-ready"))
        assert.equal(removed, true)
        assert.equal(watchdog, undefined)
        assert.equal(failure.hidden, true)
        assert.deepEqual(reports, [])
    } else {
        watchdog()
        assert.equal(spinner.hidden, true)
        assert.equal(failure.hidden, false)
        assert.deepEqual(reports, [["/startup-error", loader.dataset.reference]])
        window.dispatchEvent(new Event("vocard:dashboard-ready"))
        assert.equal(removed, true, "a late start should still reveal the working dashboard")
    }
}

test("the playback bar keeps one radio title, artist and station with the heart and no disclosure", () => {
    const controller = fs.readFileSync("src/dashboard/templates/controller.html", "utf8")
    const left = controller.match(/id="control-info">([\s\S]*?)<div class="center important">/)[1]
    assert.doesNotMatch(left, /<details\b|<summary\b|expand_less|controller-track-actions/)
    for (const id of ["controller-title", "controller-description", "controller-station", "like-btn"]) {
        assert.equal(Array.from(left.matchAll(new RegExp(`id="${id}"`, "g"))).length, 1, id)
    }
})

test("the queue's Now Playing card has no extra action row below the track details", () => {
    const queue = fs.readFileSync("src/dashboard/templates/queue.html", "utf8")
    const nowPlaying = queue.match(/id="now-playing-section"([\s\S]*?)<section[^>]*id="radio-recent-section"/)[1]
    assert.match(nowPlaying, />more_horiz<\/span>/)
    assert.doesNotMatch(nowPlaying, /id="now-playing-track-actions"/)
})

const source = ["utils", "spotify-import", "search", "radio", "library", "action", "objects", "transformer", "websocket"].map(name =>
    fs.readFileSync(`src/dashboard/assets/js/${name}.js`, "utf8")
).join("\n")
const appended = []
const localeTexts = {
    effects: { tags: {} }, resultsFoundCount: "Results",
    ipcRateLimited: "Too many requests in the dashboard. Try again in a few seconds.",
    repeatModes: { off: "Off" },
    removeTrack: "Removed {0} from the queue.",
    copyLink: "Link copied to clipboard",
    queueRemoveChanged: "The queue changed before the track could be removed.",
    context: { queueTrackActions: "Track actions", removeFromQueue: "Remove from queue" },
    trackActions: {
        youtube: "Open on YouTube", spotify: "Open on Spotify", radioSearch: "Search on YouTube",
        youtubeMusic: "Open on YouTube Music", soundcloud: "Open on SoundCloud", mp3: "Open MP3 file",
        provider: "Open track on {0}",
        copyFailed: "Copy failed. Try again.",
    },
    radio: { metadataFailed: "Radio song information unavailable. Playback continues. Retrying automatically." },
}
const view = {
    append: html => appended.push(html),
    html: () => "",
    ready() {}, empty() {}, text() {}, fadeIn() {}, fadeOut() {}, animate() {},
}
const track = {
    trackId: "track-id", title: 'R&B <Live> "Remix"', author: "O'Connor & Sons",
    artworkUrl: "https://media.example.test/cover.png?w=18&h=32", length: 60_000,
}
const portraits = []
const context = {
    URL, atob, TextDecoder,
    Image: class { constructor() { portraits.push(this) } },
    document: { getElementById: () => ({}) }, localeTexts,
    $: () => view,
}
const api = vm.runInNewContext(source + `
    ({ buildTrackRowHtml, buildTrackCardHtml, buildPlaylistCardHtml, buildPlaylistHtml, buildQueueTrackHtml, buildLyricHtml,
        DashboardSearch, searchTrackRow, members: Player.prototype.updateChannelMemberView, Track, CurrentArtistPortrait, ToastManager,
        getTracks: methods.getTracks, updatePlaylist: methods.updatePlaylist, rateLimited: methods.rateLimited,
        initPlayerState: Player.prototype.init, decode, decodeQueueTrack,
        updateTime: Player.prototype.updateTime, trackUpdate: methods.trackUpdate, updatePause: methods.updatePause,
        initPlayerSnapshot: methods.initPlayer,
        initBot: methods.initBot, closeBot: methods.closeConnection, updateRadioStations: methods.radioStations, Player, Socket,
        selectBot: Player.prototype.updateSelectedBot, DashboardLibrary,
        copyTrackText: typeof copyTrackText === "function" ? copyTrackText : null,
        copyableTrackUrl: typeof copyableTrackUrl === "function" ? copyableTrackUrl : null,
        receiveRadioMetadata: methods.radioMetadata,
        updateTrackDetails: Player.prototype.updateTrackDetails, removeTrackUpdate: methods.removeTrack, errorMessage: methods.errorMsg,
        queueMenuItems,
        removeQueuedTrack: typeof removeQueuedTrack === "function" ? removeQueuedTrack : null })`, context)

const youtubeSong = {
    ...track, trackId: "youtube-track", source: "youtube", identifier: "dQw4w9WgXcQ",
    uri: "https://example.test/redirect",
}
const spotifySong = {
    ...track, trackId: "spotify-track", source: "spotify", identifier: "3n3Ppam7vgaVa1iaRUc9Lp",
    uri: "https://open.spotify.com/track/3n3Ppam7vgaVa1iaRUc9Lp?si=example",
}

test("selectable playlist rows expose a stable Spotify ID alongside the encoded track ID", () => {
    const row = api.buildTrackRowHtml(1, spotifySong, true)
    assert.match(row, /data-id="spotify-track" data-spotify-track-id="3n3Ppam7vgaVa1iaRUc9Lp"/)
    assert.doesNotMatch(api.buildTrackRowHtml(1, youtubeSong, true), /data-spotify-track-id/)
    assert.doesNotMatch(api.buildTrackRowHtml(1, spotifySong), /data-spotify-track-id/)
})

test("search results, recently played cards and queue history leave dedicated track actions out", () => {
    for (const song of [youtubeSong, spotifySong, { ...track, source: "soundcloud" }]) {
        for (const html of [api.searchTrackRow(song), api.buildTrackCardHtml(song), api.buildQueueTrackHtml(song)]) {
            assert.match(html, /R&amp;B &lt;Live&gt; &quot;Remix&quot;/)
            assert.doesNotMatch(html, /<a\b|track-actions|data-copy-song|open_in_new|content_copy/)
        }
        assert.match(api.searchTrackRow(song), /<button[^>]+search-track-select/)
        assert.match(api.buildQueueTrackHtml(song), /more_horiz/)
    }
})

test("upcoming tracks keep their accessible trash button and regular menu actions", () => {
    const html = api.buildQueueTrackHtml(youtubeSong, { upcoming: true, canRemove: true })
    assert.doesNotMatch(html, /href=|track-actions|data-copy-song/)
    assert.match(html, /<button[^>]+queue-track-more[^>]+aria-label="Track actions · R&amp;B/)
    assert.match(html, /<button[^>]+queue-track-remove[^>]+aria-label="Remove from queue · R&amp;B/)
    assert.ok(html.includes(">delete_outline</span>"))
    assert.match(api.buildQueueTrackHtml(youtubeSong, { upcoming: true }), /queue-track-remove[^>]+ disabled/)
    assert.doesNotMatch(api.buildQueueTrackHtml(youtubeSong), /queue-track-remove/)
    assert.deepEqual(Array.from(api.queueMenuItems), ["copyLink", "skipTo", "moveTop", "moveEnd",
        "removeTrack", "getRecommendation", "getLyrics", "playlistAddTrack"])
})

test("removing an upcoming duplicate uses its current position and blocks a second request before confirmation", () => {
    assert.ok(api.removeQueuedTrack)
    const sent = []
    const player = { isDJ: true, send: op => sent.push({ ...op }) }
    const queue = { id: "queue", dataset: {}, setAttribute() {}, querySelectorAll: () => [] }
    const first = { parentElement: queue, dataset: { id: "identical-id" } }
    const second = { parentElement: queue, dataset: { id: "identical-id" } }
    const third = { parentElement: queue, dataset: { id: "third-id" } }
    const previousTimer = context.setTimeout
    context.setTimeout = () => {}
    try {
        queue.children = [first, third, second]
        player.isDJ = false
        assert.equal(api.removeQueuedTrack(player, second), false)
        player.isDJ = true
        assert.equal(api.removeQueuedTrack(player, second), true)
        assert.equal(api.removeQueuedTrack(player, first), false)
        assert.deepEqual(sent, [{ op: "removeTrack", index: 3, trackId: "identical-id" }])
        queue.children = [third, first]
        second.parentElement = null
        assert.equal(api.removeQueuedTrack(player, second), false)
        assert.equal(api.removeQueuedTrack(player, first), true)
        assert.deepEqual(sent.at(-1), { op: "removeTrack", index: 2, trackId: "identical-id" })
    } finally {
        context.setTimeout = previousTimer
    }
})

test("an invalid removal confirmation refreshes the queue without splicing a different track", () => {
    const original = [youtubeSong, spotifySong]
    for (const indexes of [[0], [1, 5], [-1], [1, 1], []]) {
        const queue = [...original]
        const sent = []
        const player = { queue, send: op => sent.push({ ...op }) }
        api.removeTrackUpdate(player, { indexes, firstTrackId: spotifySong.trackId })
        assert.deepEqual(queue, original)
        assert.deepEqual(sent, [{ op: "initPlayer" }])
    }
})

test("an accepted removal confirmation deletes the indexed occurrence", () => {
    const earlier = { ...youtubeSong, title: "Earlier repeat" }
    const queue = [earlier, spotifySong, youtubeSong]
    const sent = []
    const toasts = []
    const player = { queue, send: op => sent.push(op), updateCurrentQueuePos() {}, tm: { showToast: (...toast) => toasts.push(toast) } }
    api.removeTrackUpdate(player, { indexes: [2], firstTrackId: youtubeSong.trackId, requesterId: "1" })
    assert.deepEqual(queue, [earlier, spotifySong])
    assert.deepEqual(sent, [])
    assert.deepEqual(toasts, [["1", 'Removed R&B <Live> "Remix" from the queue.']])
})

test("a stale queue error requests a fresh snapshot and keeps the localizable incident", () => {
    const sent = []
    const toasts = []
    const player = { send: op => sent.push({ ...op }), tm: { showToast: (...toast) => toasts.push(toast) } }
    api.errorMessage(player, { level: "error", msg: "fallback", code: "IPC_QUEUE_REMOVE_CHANGED", reference: "a".repeat(32) })
    assert.deepEqual(sent, [{ op: "initPlayer" }])
    assert.match(toasts[0][1], /IPC_QUEUE_REMOVE_CHANGED · a{32}/)
})

test("a malformed provider ID or radio stream cannot produce an external track link", () => {
    for (const song of [
        { ...youtubeSong, identifier: "dQw4w9WgXcQ\n" },
        { ...youtubeSong, identifier: "dQw4w9WgXcQ&next=example" },
        { ...spotifySong, identifier: "spotify:track:3n3Ppam7vgaVa1iaRUc9Lp" },
        { ...track, source: "http", isStream: true, uri: "https://example.test/private-stream" },
    ]) assert.doesNotMatch(api.buildQueueTrackHtml(song), /href=/)
    assert.doesNotMatch(api.buildTrackCardHtml({ ...track, playOnClick: true, isStream: true, source: "http" }), /data-copy-song=/)
})

test("the link-copy menu keeps direct SoundCloud tracks and drops non-canonical addresses", () => {
    assert.ok(api.copyableTrackUrl)
    const soundCloud = uri => api.copyableTrackUrl({ source: "soundcloud", uri })
    assert.equal(soundCloud("https://m.soundcloud.com/artist/song?utm_source=share#t=12"), "https://soundcloud.com/artist/song")
    assert.equal(api.copyableTrackUrl(youtubeSong), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    for (const uri of ["https://on.soundcloud.com/short", "http://soundcloud.com/artist/song",
        "https://soundcloud.com@one.example/artist/song", "https://soundcloud.com:8443/artist/song",
        "https://soundcloud.com/artist/sets/a-playlist", "https://soundcloud.com/artist/song/s-secret",
        "https://soundcloud.com/redirect/elsewhere"]) assert.equal(soundCloud(uri), "", uri)
})

test("the link-copy menu retains the public pages for Bandcamp, Twitch, Vimeo and Nico", () => {
    for (const [source, uri, canonical] of [
        ["bandcamp", "https://the-artist.bandcamp.com/track/a-song/?from=search#details", "https://the-artist.bandcamp.com/track/a-song"],
        ["twitch", "https://m.twitch.tv/music_channel?referrer=share", "https://www.twitch.tv/music_channel"],
        ["vimeo", "https://vimeo.com/76979871?share=copy#t=10", "https://vimeo.com/76979871"],
        ["vimeo", "https://player.vimeo.com/video/76979871?autoplay=1", "https://vimeo.com/76979871"],
        ["nico", "https://nicovideo.jp/watch/nm12345/?from=share", "https://www.nicovideo.jp/watch/nm12345"],
        ["niconico", "https://nico.ms/sm9?ref=share", "https://www.nicovideo.jp/watch/sm9"],
    ]) assert.equal(api.copyableTrackUrl({ source, uri }), canonical, uri)
})

test("link copying excludes other sources, playback endpoints and secret-bearing path variants", () => {
    for (const [source, uri] of [
        ["http", "https://the-artist.bandcamp.com/track/a-song"],
        ["vimeo", "https://the-artist.bandcamp.com/track/a-song"],
        ["bandcamp", "https://the-artist.bandcamp.com.example.test/track/a-song"],
        ["bandcamp", "https://www.bandcamp.com/track/a-song"],
        ["bandcamp", "https://sub.the-artist.bandcamp.com/track/a-song"],
        ["bandcamp", "https://the-artist.bandcamp.com/album/something"],
        ["bandcamp", "https://t4.bcbits.com/stream/song/mp3"],
        ["twitch", "https://www.twitch.tv/directory"],
        ["twitch", "https://user@www.twitch.tv/music_channel"],
        ["twitch", "https://usher.ttvnw.net/api/channel/hls/music_channel.m3u8"],
        ["twitch", "https://www.twitch.tv/music_channel/stream.mp4"],
        ["vimeo", "https://vimeo.com/76979871/a1b2c3d4e5"],
        ["vimeo", "https://player.vimeo.com/video/76979871?h=a1b2c3d4e5"],
        ["vimeo", "https://player.vimeo.com:8443/video/76979871"],
        ["vimeo", "https://not-public.vimeo.com/76979871"],
        ["nico", "https://www.nicovideo.jp/watch/sm9/video.mp4"],
        ["niconico", "https://nico.ms/redirect?url=https://example.test/"],
    ]) assert.equal(api.copyableTrackUrl({ source, uri }), "", uri)
})

test("clipboard confirms completed writes and reports rejected or unavailable access", async () => {
    const notices = []
    const writes = []
    const player = { tm: { showToast: (...notice) => notices.push(notice) } }
    let finishWrite
    context.console = { warn() {} }
    context.navigator = { clipboard: { writeText: value => {
        writes.push(value)
        return new Promise(resolve => { finishWrite = resolve })
    } } }
    assert.ok(api.copyTrackText)
    const link = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    const pending = api.copyTrackText(player, link, localeTexts.copyLink)
    assert.deepEqual(notices, [])
    assert.deepEqual(writes, [link])
    finishWrite()
    await pending
    assert.deepEqual(notices.shift(), ["success", "Link copied to clipboard"])
    context.navigator.clipboard.writeText = () => Promise.reject(new Error("denied"))
    await api.copyTrackText(player, link, localeTexts.copyLink)
    context.navigator = {}
    await api.copyTrackText(player, link, localeTexts.copyLink)
    assert.equal(notices.length, 2)
    for (const [type, message] of notices) {
        assert.equal(type, "error")
        assert.match(message, /Copy failed.*DASHBOARD_CLIPBOARD_[A-Z_]+ · [\w-]+/)
    }
})

function trackDetailsSelectors() {
    const elements = new Map()
    return id => {
        if (!elements.has(id)) elements.set(id, {
            content: "", markup: "", text(value) {
                if (value === undefined) return this.content
                this.content = value
                this.markup = ""
                return this
            },
            html(value) {
                this.markup = value
                this.content = value.replace(/<[^>]*>/g, "").replace(/&(amp|lt|gt|quot|#39);/g,
                    (_, entity) => ({ amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" })[entity])
                return this
            },
            prop(name, value) { this[name] = value },
            attr(name, value) { this[name] = value; return this },
            toggleClass(name, active) { this[name] = active },
            siblings() { return this }, css() {}, removeClass() {}, addClass() {},
        })
        return elements.get(id)
    }
}

test("the playback bar links the title itself to the original provider", () => {
    const soundCloud = { ...track, source: "soundcloud", uri: "https://m.soundcloud.com/artist/song?utm_source=share#t=12" }
    const cases = [
        [youtubeSong, "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "YouTube"],
        [{ ...youtubeSong, source: "youtube_music" }, "https://music.youtube.com/watch?v=dQw4w9WgXcQ", "YouTube Music"],
        [{ ...youtubeSong, uri: "https://music.youtube.com/watch?v=dQw4w9WgXcQ" }, "https://music.youtube.com/watch?v=dQw4w9WgXcQ", "YouTube Music"],
        [spotifySong, "https://open.spotify.com/track/3n3Ppam7vgaVa1iaRUc9Lp", "Spotify"],
        [soundCloud, "https://soundcloud.com/artist/song", "SoundCloud"],
    ]
    const oldQuery = context.$
    const selector = trackDetailsSelectors()
    context.$ = selector
    try {
        const player = Object.create(api.Player.prototype)
        for (const [currentTrack, href, provider] of cases) {
            player.currentTrack = currentTrack
            api.updateTrackDetails.call(player)
            assert.equal(selector("#controller-title").content, 'R&B <Live> "Remix"')
            assert.equal(selector("#controller-title").title, 'R&B <Live> "Remix"')
            assert.equal(selector("#controller-track-actions").markup, "")
            const action = selector("#controller-title").markup
            assert.deepEqual(Array.from(action.matchAll(/<a\b[^>]*\bhref="([^"]+)"/g), match => match[1]), [href])
            assert.ok(action.includes(` · Open on ${provider}"`), action)
            assert.match(action, />R&amp;B &lt;Live&gt; &quot;Remix&quot;<\/a>/)
            assert.match(action, /target="_blank" rel="noopener noreferrer"/)
            assert.doesNotMatch(action, /data-copy-song|<button/)
        }
    } finally {
        context.$ = oldQuery
    }
})

function withPlaybackArtwork(check) {
    const previous = { $: context.$, Image: context.Image, ColorThief: context.ColorThief }
    const covers = []
    let shadow = ""
    const element = {
        fadeIn() {}, fadeOut() {}, is() { return false },
        css(property, value) { shadow = typeof property === "string" ? value : property["box-shadow"] },
        clone() {
            const image = new context.Image()
            return { 0: image, on(event, handler) { image["on" + event] = handler } }
        },
    }
    context.$ = () => element
    context.Image = class {
        constructor() { covers.push(this) }
        naturalWidth = 32
        naturalHeight = 32
    }
    context.ColorThief = class {
        getColor(image) {
            if (image.palette instanceof Error) throw image.palette
            return image.palette
        }
    }
    const player = Object.assign(Object.create(api.Player.prototype), {
        currentQueuePosition: 0, likeBtn: { toggleClass() {} }, positionBar: { attr() {} },
        updateImage() {}, updateQueueList() {},
    })
    try {
        check({
            covers, shadow: () => shadow,
            select(track) { player.queue = [track]; player.updateCurrentQueuePos() },
        })
    } finally {
        Object.assign(context, previous)
    }
}

test("the Spotify cover leaves the player neutral when image decoding or color extraction fails", () => {
    withPlaybackArtwork(({ covers, select, shadow }) => {
        select({ ...spotifySong, artworkUrl: "/static/img/notFound.png" })
        assert.equal(covers.length, 0)
        assert.equal(shadow(), "")

        select(spotifySong)
        covers.at(-1).onerror?.()
        assert.equal(shadow(), "")

        for (const palette of [new TypeError("Palette is empty"), null, [], [12, NaN, 30]]) {
            select(spotifySong)
            const cover = covers.at(-1)
            cover.palette = palette
            assert.doesNotThrow(() => cover.onload())
            assert.equal(shadow(), "")
        }
    })
})

test("the player colors only the current Spotify cover and ignores a late request from a previous track", () => {
    withPlaybackArtwork(({ covers, select, shadow }) => {
        select(spotifySong)
        const firstCover = covers.at(-1)
        assert.equal(firstCover.src, spotifySong.artworkUrl)
        assert.equal(firstCover.crossOrigin, "anonymous")

        select({ ...spotifySong, trackId: "next", artworkUrl: "https://media.example.test/next.png" })
        const secondCover = covers.at(-1)
        secondCover.palette = [200, 150, 100]
        secondCover.onload()
        assert.equal(shadow(), "inset 0 -90px 30px rgba(140,105,70, 0.6)")

        firstCover.palette = [10, 20, 30]
        firstCover.onload()
        assert.equal(shadow(), "inset 0 -90px 30px rgba(140,105,70, 0.6)")

        select(youtubeSong)
        secondCover.onload()
        assert.equal(shadow(), "")
    })
})

test("the playback bar links a finite MP3 file on a public HTTPS host", () => {
    const selector = trackDetailsSelectors()
    const oldQuery = context.$
    context.$ = selector
    try {
        const player = Object.create(api.Player.prototype)
        const uri = "https://media.example.com/audio/Single%20Track.MP3"
        for (const source of [{ source: "mp3" }, { source: "http", isStream: false }]) {
            player.currentTrack = { ...track, ...source, uri }
            api.updateTrackDetails.call(player)
            const action = selector("#controller-title").markup
            assert.deepEqual(Array.from(action.matchAll(/<a\b[^>]*\bhref="([^"]+)"/g), match => match[1]), [uri])
            assert.match(action, / · Open MP3 file"/)
            assert.match(action, />R&amp;B &lt;Live&gt; &quot;Remix&quot;<\/a>/)
        }
    } finally {
        context.$ = oldQuery
    }
})

test("the playback bar links individual public Bandcamp, Vimeo and Niconico tracks", () => {
    const selector = trackDetailsSelectors()
    const oldQuery = context.$
    context.$ = selector
    try {
        const player = Object.create(api.Player.prototype)
        const cases = [
            ["bandcamp", "https://the-artist.bandcamp.com/track/a-song/?from=search", "https://the-artist.bandcamp.com/track/a-song", "Bandcamp"],
            ["vimeo", "https://player.vimeo.com/video/76979871?autoplay=1", "https://vimeo.com/76979871", "Vimeo"],
            ["nico", "https://nicovideo.jp/watch/nm12345/?from=share", "https://www.nicovideo.jp/watch/nm12345", "Niconico"],
            ["niconico", "https://nico.ms/sm9?ref=share", "https://www.nicovideo.jp/watch/sm9", "Niconico"],
        ]
        for (const [source, uri, canonical, provider] of cases) {
            player.currentTrack = { ...track, source, uri }
            api.updateTrackDetails.call(player)
            const action = selector("#controller-title").markup
            assert.deepEqual(Array.from(action.matchAll(/<a\b[^>]*\bhref="([^"]+)"/g), match => match[1]), [canonical])
            assert.ok(action.includes(` · Open track on ${provider}"`), action)
            assert.match(action, />R&amp;B &lt;Live&gt; &quot;Remix&quot;<\/a>/)
        }
    } finally {
        context.$ = oldQuery
    }
})

test("the playback bar clears the link when the new track lacks a safe direct address", () => {
    const selector = trackDetailsSelectors()
    const oldQuery = context.$
    context.$ = selector
    try {
        const player = Object.create(api.Player.prototype)
        for (const currentTrack of [
            { ...track, source: "soundcloud", uri: "https://soundcloud.com/artist/song?secret_token=s-private" },
            { ...track, source: "soundcloud", uri: "https://soundcloud.com/artist/sets/a-playlist" },
            { ...track, source: "soundcloud", uri: "https://soundcloud.com.evil.example/artist/song" },
            { ...track, source: "twitch", isStream: true, uri: "https://www.twitch.tv/music_channel" },
            { ...track, source: "twitch", isStream: false, uri: "https://www.twitch.tv/music_channel" },
            { ...track, source: "bandcamp", uri: "https://artist.bandcamp.com/album/something" },
            { ...track, source: "bandcamp", uri: "https://artist.bandcamp.com/track/a-song?token=private" },
            { ...track, source: "vimeo", uri: "https://player.vimeo.com/video/76979871?h=a1b2c3d4e5" },
            { ...track, source: "niconico", uri: "https://nico.ms/redirect?url=https://example.test/" },
            { ...track, source: "http", uri: "https://player.local/song.mp3?signature=secret" },
            { ...track, source: "http", uri: "https://media.example.com/live.mp3" },
            { ...track, source: "http", isStream: true, uri: "https://radio.example.com/live.mp3" },
            { ...track, source: "mp3", isStream: true, uri: "https://radio.example.com/live.mp3" },
            ...[
                "https://media.example.com/audio.mp3?signature=private",
                "https://media.example.com/audio.mp3#private",
                "https://user:pass@media.example.com/audio.mp3",
                "https://media.example.com:8443/audio.mp3",
                "https://127.0.0.1/audio.mp3",
                "https://0x7f000001/audio.mp3",
                "https://[::1]/audio.mp3",
                "https://localhost/audio.mp3",
                "https://nas.local/audio.mp3",
                "https://media.home.arpa/audio.mp3",
                "https://audio.internal/song.mp3",
                "https://media.example.com/audio.mp3/redirect",
                "http://media.example.com/audio.mp3",
                "file:///C:/music/audio.mp3",
            ].map(uri => ({ ...track, source: "http", isStream: false, uri })),
            { ...youtubeSong, identifier: "invalid" },
            undefined,
        ]) {
            player.currentTrack = spotifySong
            api.updateTrackDetails.call(player)
            assert.match(selector("#controller-title").markup, /<a\b[^>]*open\.spotify\.com/)
            player.currentTrack = currentTrack
            api.updateTrackDetails.call(player)
            assert.equal(selector("#controller-track-actions").markup, "")
            assert.doesNotMatch(selector("#controller-title").markup, /<a\b/)
        }
    } finally {
        context.$ = oldQuery
    }
})

test("live radio metadata updates both player views without reloading and exposes the full text", () => {
    const guildId = "123456789012345679"
    const radio = { ...track, title: "Jazz station", author: "Radio", source: "http", isStream: true, uri: "https://example.test/stream" }
    const radioNow = { stationId: "jazz", station: "Jazz station", artist: "The A & B", title: "Song <live>" }
    const radioRecent = [radioNow, { ...radioNow, title: "Previous" }, { ...radioNow, artist: "", title: "Invalid" }]
    const selector = trackDetailsSelectors()
    const oldQuery = context.$
    context.$ = selector
    try {
        const player = Object.assign(Object.create(api.Player.prototype), {
            guildId, currentTrack: radio, isConnected: true,
            selectedBot: { radioStations: [{ id: "jazz", name: "Jazz station", trackId: radio.trackId }] },
            currentQueuePosition: 0, updateCurrentQueuePos() { return this.currentTrack }, updateTime() {},
            send() {},
        })
        assert.ok(api.updateTrackDetails && api.receiveRadioMetadata, "the playing track has a radio metadata renderer")
        const trackUpdate = fields => api.trackUpdate(player, {
            op: "trackUpdate", guildId, playbackId: "radio-1", trackId: radio.trackId, currentQueuePosition: 1,
            radioNow, radioRecent, ...fields,
        })
        const receive = fields => api.receiveRadioMetadata(player, {
            op: "radioMetadata", guildId, playbackId: "radio-1", radioNow, radioRecent, ...fields,
        })
        trackUpdate({ radioNow: null, radioRecent: [] })
        api.updateTrackDetails.call(player)
        assert.equal(selector("#controller-title").content, "Jazz station")
        receive({})
        assert.equal(selector("#controller-title").content, "Song <live>")
        assert.match(selector("#controller-title").markup, /youtube\.com\/results\?search_query=The\+A\+%26\+B\+Song\+%3Clive%3E/)
        assert.equal(selector("#controller-description").content, "The A & B")
        assert.equal(selector("#now-playing-description").content, "The A & B")
        assert.equal(selector("#now-playing-station").content, "Jazz station")
        assert.match(selector("#now-playing-title").markup, /youtube\.com\/results\?search_query=The\+A\+%26\+B\+Song\+%3Clive%3E/)
        assert.equal(selector("#controller-track-actions").markup, "")
        assert.equal(selector("#now-playing-track-actions").markup, "")
        assert.doesNotMatch(selector("#radio-recent-list").markup, /Song &lt;live&gt;/)
        assert.match(selector("#radio-recent-list").markup, /youtube\.com\/results\?search_query=The\+A\+%26\+B\+Previous[^>]*>Previous<\/a>/)
        assert.doesNotMatch(selector("#radio-recent-list").markup, /data-copy-song|content_copy|track-actions/)
        assert.doesNotMatch(selector("#radio-recent-list").markup, /Invalid|data-id=|data-play-on-click|example\.test/)
        receive({ playbackId: "older", radioNow: null, radioRecent: [] })
        receive({ guildId: "123456789012345680", radioNow: null, radioRecent: [] })
        api.updateTrackDetails.call(player)
        assert.equal(selector("#controller-title").content, "Song <live>")
        assert.equal(selector("#radio-recent-section").hidden, false)
        const longTitle = "A long radio title ".repeat(9).trim()
        receive({ radioNow: { ...radioNow, title: longTitle } })
        assert.equal(selector("#controller-title").content, longTitle)
        assert.equal(Array.from(selector("#controller-title").markup.matchAll(/<a\b/g)).length, 1)
        assert.equal(selector("#controller-title").title, longTitle)
        assert.equal(selector("#controller-description").content, "The A & B")
        assert.equal(selector("#controller-station").content, "Jazz station")
        assert.equal(selector("#controller-station").hidden, false)
        assert.match(selector("#radio-recent-list").markup, /Song &lt;live&gt;/)

        receive({ radioNow: null, radioError: "e".repeat(32) })
        api.updateTrackDetails.call(player)
        assert.equal(selector("#controller-title").content, "Jazz station")
        assert.doesNotMatch(selector("#controller-title").markup, /<a\b/)
        assert.equal(selector("#controller-description").content, "")
        assert.equal(selector("#controller-station").hidden, true)
        assert.match(selector("#now-playing-radio-status").content, /Playback continues.*AUDIO_RADIO_METADATA_FAILED · e{32}/)
        receive({ radioNow: null, radioError: "not-a-reference" })
        api.updateTrackDetails.call(player)
        assert.equal(selector("#now-playing-radio-status").hidden, true)

        trackUpdate({ playbackId: "radio-2", radioNow: null })
        receive({})
        api.updateTrackDetails.call(player)
        assert.equal(selector("#controller-title").content, "Jazz station")
        assert.equal(selector("#controller-track-actions").markup, "")
        assert.equal(selector("#now-playing-station").hidden, true)
        player.currentTrack = undefined
        trackUpdate({ playbackId: null, trackId: null, radioNow: null })
        receive({ playbackId: "radio-2" })
        api.updateTrackDetails.call(player)
        assert.equal(selector("#now-playing-title").markup, "")
        assert.equal(selector("#radio-recent-section").hidden, true)
        assert.equal(player.radioRecent[0].title, "Song <live>", "stopping preserves the player's recent history")
        player.currentTrack = spotifySong
        trackUpdate({ playbackId: "spotify-1", trackId: spotifySong.trackId, radioNow: null })
        api.updateTrackDetails.call(player)
        assert.equal(selector("#radio-recent-section").hidden, true)
        assert.match(selector("#now-playing-title").markup, /open\.spotify\.com\/track\/3n3Ppam7vgaVa1iaRUc9Lp/)
        assert.equal(selector("#now-playing-track-actions").markup, "")
        assert.match(selector("#controller-title").markup, /open\.spotify\.com\/track\/3n3Ppam7vgaVa1iaRUc9Lp/)

        player.currentTrack = radio
        const longHistory = Array.from({ length: 14 }, (_, index) => ({ ...radioNow, title: `Title ${index + 1}` }))
        trackUpdate({ playbackId: "radio-3", radioRecent: longHistory })
        api.updateTrackDetails.call(player)
        assert.equal(Array.from(selector("#radio-recent-list").markup.matchAll(/class="radio-recent-song"/g)).length, 12)
        assert.match(selector("#radio-recent-list").markup, />Title 12<\/a>/)
    } finally {
        context.$ = oldQuery
    }
})

test("radio history follows pause, resume, station changes and the playback-ended event", () => {
    const guildId = "123456789012345679"
    const jazz = { id: "jazz", name: "Jazz", trackId: "jazz-track" }
    const local = { id: "local", name: "Local", trackId: "local-track" }
    const first = { stationId: jazz.id, station: jazz.name, artist: "Jazz band", title: "First song" }
    const previous = { ...first, title: "Previous song" }
    const recent = [first, previous]
    const selector = trackDetailsSelectors()
    const previousQuery = context.$
    context.$ = selector
    try {
        const player = Object.assign(Object.create(api.Player.prototype), {
            guildId, selectedBot: { radioStations: [jazz, local] }, isConnected: true, repeat: "off",
            timer: { start() {}, stop() {} }, tm: { showToast() {} }, artistPortrait: { update() {} },
            updateCurrentQueuePos() { return this.currentTrack }, updateTime() {},
        })
        const message = (op, fields = {}) => player.handleMessage(JSON.stringify({ op, guildId, ...fields }))
        player.currentTrack = { ...track, title: jazz.name, source: "http", isStream: true, trackId: jazz.trackId }
        message("trackUpdate", { trackId: jazz.trackId, playbackId: "radio-1", radioStationId: jazz.id, radioNow: first, radioRecent: recent })
        assert.equal(selector("#radio-recent-section").hidden, false)
        const stored = player.radioRecent
        message("updatePause", { pause: true })
        assert.equal(selector("#radio-recent-section").hidden, true)
        assert.equal(selector("#controller-title").content, first.title)
        assert.equal(player.radioRecent, stored)
        message("updatePause", { pause: false })
        assert.equal(selector("#radio-recent-section").hidden, false)
        assert.match(selector("#radio-recent-list").markup, /Previous song/)
        message("radioMetadata", { playbackId: "radio-1", radioStationId: null, radioNow: null, radioRecent: recent })
        assert.equal(selector("#radio-recent-section").hidden, true, "hide history as soon as the engine confirms the end")
        assert.equal(player.radioRecent.length, 2)

        player.currentTrack = { ...player.currentTrack, title: local.name, trackId: local.trackId }
        message("trackUpdate", { trackId: local.trackId, playbackId: "radio-2", radioStationId: local.id })
        message("radioMetadata", { playbackId: "radio-1", radioStationId: jazz.id, radioNow: first, radioRecent: [] })
        assert.equal(selector("#controller-title").content, local.name)
        assert.equal(selector("#radio-recent-section").hidden, false)
        assert.match(selector("#radio-recent-list").markup, /First song/)
    } finally {
        context.$ = previousQuery
    }
})

test("switching bots clears radio state for an old station even when both catalogues contain it", () => {
    const station = { id: "local", name: "Local Radio", trackId: "local-track" }
    const firstBot = { id: "1", name: "First", radioStations: [station] }
    const secondBot = { id: "2", name: "Second", radioStations: [station] }
    const selector = trackDetailsSelectors()
    const previousQuery = context.$
    context.$ = selector
    try {
        const player = Object.assign(Object.create(api.Player.prototype), {
            currentTrack: { ...track, title: station.name, source: "http", isStream: true, trackId: station.trackId },
            selectedBot: firstBot, bots: new Map([[firstBot.id, firstBot], [secondBot.id, secondBot]]),
            isConnected: true, send() {}, updateSelectedBotView() {},
        })
        player.updateTrackDetails()
        assert.equal(selector("#playback-controller")["is-radio"], true, "the older snapshot identifies a station using the catalogue")
        player.updateSelectedBot(secondBot.id)
        assert.equal(selector("#playback-controller")["is-radio"], false)
        assert.equal(selector("#radio-recent-section").hidden, true)
    } finally {
        context.$ = previousQuery
    }
})

test("an explicit station ID identifies redirected radio tracks until that playback changes", () => {
    const guildId = "123456789012345679"
    const station = { id: "jazz", name: "Jazz station", trackId: "catalogue-encoding" }
    const radio = { ...track, trackId: "redirected-encoding", title: "Live HTTP stream", source: "http", isStream: true }
    const song = { stationId: station.id, station: station.name, artist: "The Band", title: "The Song" }
    const updated = { ...song, title: "Another song" }
    const player = Object.assign(Object.create(api.Player.prototype), {
        guildId, selectedBot: { radioStations: [station] }, currentTrack: radio,
        init() { this.queue = [] }, updateCurrentQueuePos() { return this.currentTrack }, updateTime() {},
        updateVolume() {}, updateTrackDetails() {}, updateChannelMemberView() {}, updateFilterView() {},
        volumeBar: { attr() {}, removeAttr() {} }, send() {},
    })
    const previousQuery = context.$
    context.$ = () => ({ sortable() {} })
    try {
        api.initPlayerSnapshot(player, {
            guildId, users: [], tracks: [], isPlaying: true, trackId: radio.trackId, playbackId: "redirected-1",
            radioStationId: station.id, radioNow: song, radioRecent: [song],
        })
    } finally {
        context.$ = previousQuery
    }
    const receive = (next, fields = {}) => api.receiveRadioMetadata(player, {
        guildId, playbackId: "redirected-1", radioNow: next, radioRecent: [next], ...fields,
    })
    assert.equal(player.currentRadioStation(), station)
    receive(updated)
    assert.equal(player.radioNow.title, "Another song")
    receive({ ...updated, stationId: "different" })
    assert.equal(player.radioNow.stationId, station.id, "a station mismatch must leave the recognized song in place")

    const update = (token, fields = {}) => api.trackUpdate(player, {
        guildId, trackId: player.currentTrack.trackId, playbackId: token, radioNow: null, ...fields,
    })
    update("redirected-2", { radioStationId: station.id })
    assert.equal(player.currentRadioStation(), station)
    receive(updated)
    assert.equal(player.radioNow, null, "metadata from a previous playback cannot reappear")
    player.currentTrack = { ...radio, trackId: "another-stream" }
    assert.equal(player.currentRadioStation(), null, "a different queue entry cannot inherit the station ID")
    update("redirected-3")
    assert.equal(player.currentRadioStation(), null, "an older track update cannot inherit the explicit ID")

    player.currentTrack = { ...radio, trackId: station.trackId }
    update("legacy")
    assert.equal(player.currentRadioStation(), station, "older snapshots resolve via catalogue encoding")
    update("no-station", { radioStationId: null })
    assert.equal(player.currentRadioStation(), null, "an explicit null is authoritative")
})

test("toast bursts keep the visible notice and the ten most recent pending notices", () => {
    const manager = new api.ToastManager({ users: {} })
    const shown = []
    manager.fancyAlerts.show = notice => shown.push(notice)
    for (let i = 0; i <= 30; i++) manager.showToast("info", `notice ${i}`)

    assert.deepEqual(shown.map(notice => notice.msg), ["notice 0"])
    for (let i = 0; i < shown.length; i++) shown[i].onClose()
    assert.deepEqual(shown.slice(1).map(notice => notice.msg),
        Array.from({ length: 10 }, (_, i) => `notice ${i + 21}`))
})

test("routine notices cannot push a pending error out of the toast queue", () => {
    const manager = new api.ToastManager({ users: {} })
    const shown = []
    manager.fancyAlerts.show = notice => shown.push(notice)
    manager.showToast("info", "visible notice")
    manager.showToast("error", "DASHBOARD_COMMAND_FAILED · test-reference")
    for (let i = 0; i < 30; i++) manager.showToast("info", `notice ${i}`)

    shown[0].onClose()
    assert.equal(shown[1].msg, "DASHBOARD_COMMAND_FAILED · test-reference")
})

for (const html of [api.buildTrackRowHtml(1, track), api.buildTrackCardHtml(track)]) {
    assert.match(html, /R&amp;B &lt;Live&gt; &quot;Remix&quot;/)
    assert.match(html, /O&#39;Connor &amp; Sons/)
    assert.match(html, /src="https:\/\/media\.example\.test\/cover\.png\?w=18&amp;h=32"/)
}
const selectableTrack = api.buildTrackRowHtml(4, track, true)
assert.match(selectableTrack, /type="checkbox" class="playlist-track-choice" value="3"/)
assert.match(selectableTrack, /aria-label="R&amp;B &lt;Live&gt; &quot;Remix&quot; · O&#39;Connor &amp; Sons"/)
assert.doesNotMatch(api.buildTrackRowHtml(4, track), /playlist-track-choice/)

const previousQuery = context.$
const limitNotices = []
const previousChangePage = context.changePage
context.changePage = () => { throw Error("A dashboard rate limit must stay on the current page") }
api.rateLimited({ tm: { showToast: (...args) => limitNotices.push(args) } }, { reference: "e".repeat(32) })
assert.deepEqual(limitNotices, [["error", `Too many requests in the dashboard. Try again in a few seconds. (IPC_REQUEST_RATE_LIMITED · ${"e".repeat(32)})`]])
context.changePage = previousChangePage
let fieldError
const legacyToasts = []
localeTexts.spotifyImport = { errors: { SPOTIFY_IMPORT_FAILED: "Could not add playlist. Try again.", SPOTIFY_IMPORT_RATE_LIMIT: "Try again later." } }
context.$ = selector => {
    if (selector === ".section.footer") return view
    assert.match(selector, /playlistUrl/)
    return {
        is: () => true,
        addClass: () => ({ find: () => ({ text: message => { fieldError = message } }) }),
    }
}
api.updatePlaylist({ tm: { showToast: (...args) => legacyToasts.push(args) } }, {
    status: "spotifyError", code: "SPOTIFY_IMPORT_RATE_LIMIT", reference: "b".repeat(32),
})
assert.equal(fieldError, `Try again later. (SPOTIFY_IMPORT_RATE_LIMIT · ${"b".repeat(32)})`)
assert.equal(legacyToasts.length, 0)
localeTexts.playlist = { type: { link: "link" } }
const loadingPage = api.buildPlaylistHtml("203", {
    type: "link", name: "Legacy playlist", uri: "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
}, "user-playlist")
assert.match(loadingPage, /class="[^"]*playlist-more"/)
assert.match(loadingPage, /class="center playlist-loading"/)

test("a saved Spotify playlist identifies its owner and Discord importer separately", () => {
    Object.assign(localeTexts.spotifyImport, { owner: "Spotify owner", importedBy: "Imported by",
        unknown: "Unavailable" })
    const playlist = { type: "link", name: "Library", uri: "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
        spotifyOwnerName: "<Spotify owner>", spotifyOwnerUrl: "https://open.spotify.com/user/playlist-owner?si=tracking",
        importedByName: "<Discord DJ>" }
    const previousAppendCount = appended.length
    const query = context.$
    context.$ = () => view
    try {
        api.Player.prototype.updatePlaylistSelector.call({ playlists: { "203": playlist } })
    } finally {
        context.$ = query
    }
    assert.match(appended.slice(previousAppendCount)[0], /Library<\/p>\s*<p[^>]+>Import · &lt;Discord DJ&gt;<\/p>/)
    const render = (id, value) => {
        context.$ = () => view
        try {
            return api.buildPlaylistHtml(id, value, "user-playlist")
        } finally {
            context.$ = query
        }
    }
    const page = render("203", playlist)
    assert.match(page, /Spotify owner[\s\S]*href="https:\/\/open\.spotify\.com\/user\/playlist-owner"[^>]*>&lt;Spotify owner&gt;<\/a>/)
    assert.match(page, /Imported by[\s\S]*&lt;Discord DJ&gt;/)
    const legacy = render("204", { ...playlist, spotifyOwnerName: null,
        spotifyOwnerUrl: null, importedByName: null })
    assert.equal(legacy.match(/Unavailable/g)?.length, 2)
    const badLink = render("205", { ...playlist,
        spotifyOwnerUrl: "https://open.spotify.com.example/user/playlist-owner" })
    assert.doesNotMatch(badLink, /example\/user|href="https:\/\/open\.spotify\.com\/user/)
    assert.match(badLink, /&lt;Spotify owner&gt;/)
})
const loadStatus = { hidden: true }
let loadingRemoved = false
const previousDocument = context.document
context.document = {
    getElementById: id => id === "playlist-page-203" && {
        querySelector: selector => selector === ".playlist-operation-status" ? loadStatus : { remove() { loadingRemoved = true } },
    },
}
api.updatePlaylist({ tm: { showToast: (...args) => legacyToasts.push(args) } }, {
    status: "spotifyError", playlistId: "203", code: "SPOTIFY_IMPORT_RATE_LIMIT",
})
assert.equal(loadingRemoved, true)
assert.equal(loadStatus.hidden, false)
assert.match(loadStatus.textContent, /SPOTIFY_IMPORT_RATE_LIMIT/)
context.document = previousDocument
context.$ = previousQuery
const playlist = api.buildPlaylistCardHtml({ id: 4, title: "A < B", imageUrl: "ftp://media.example.test/cover.png" })
assert.match(playlist, /A &lt; B/)
assert.match(playlist, /src="\/static\/img\/notFound\.png"/)

const spotifyTrack = new api.Track({ ...track, artworkUrl: undefined, sourceName: "spotify" })
const searchRow = api.searchTrackRow(spotifyTrack)
assert.match(searchRow, /R&amp;B &lt;Live&gt;/)
assert.match(searchRow, /data-source="spotify">Spotify/)
const scTrack = new api.Track({ ...track, sourceName: "soundcloud" })
assert.match(api.searchTrackRow(scTrack), /data-source="soundcloud">SoundCloud/)
assert.match(searchRow, /src="\/static\/img\/notFound\.png"/)
api.members.call({ users: { 1: { userId: "1", name: 'A "B" & Co', avatarUrl: "/static/img/notFound.png" } } })
assert.match(appended.pop(), /src="\/static\/img\/notFound\.png" alt="A &quot;B&quot; &amp; Co"/)

const lyrics = api.buildLyricHtml("test-lyrics", { title: "A < B", lyrics: { default: ["A & B\nC < D"] } })
assert.match(lyrics, /A &lt; B/)
assert.match(lyrics, /A &amp; B<br>C &lt; D/)

const refreshedPlayer = {
    searchList: ["visible-search-result"], updateCurrentQueuePos() {}, updateSelectedBotView() {},
    updateChannelMemberView() {}, updateFilterView() {}, updateInfo() {}, updateVolume() {}, volumeBar: { attr() {} },
}
api.initPlayerState.call(refreshedPlayer)
assert.deepEqual(refreshedPlayer.searchList, ["visible-search-result"])

const clock = {
    currentPosition: 12_300, isPaused: true, currentTrack: track, startTime: { text(value) { clock.label = value } },
    positionBar: { attr() { return 500 } }, timer: { stop() {} }, updateBar() {},
    updateCurrentQueuePos() { return track }, updateTime: api.updateTime,
}
api.updateTime.call(clock)
api.updateTime.call(clock)
assert.equal(clock.currentPosition, 12_300, "repainting a paused player must not advance the song")
assert.equal(clock.label, "00:12")
clock.tm = { showToast() {} }
api.updatePause(clock, { pause: true, currentPosition: 12_785 })
api.updateTime.call(clock, 1000)
assert.equal(clock.currentPosition, 12_785, "pause must use the confirmed timestamp")
api.updatePause(clock, { pause: false })
assert.equal(clock.currentPosition, 12_785, "backwards-compatible resume")
api.trackUpdate(clock, { currentQueuePosition: 2, trackId: track.trackId, currentPosition: 3500, isPaused: false })
assert.equal(clock.currentPosition, 3500, "use the new track position immediately")
api.updateTime.call(clock, 1000)
assert.equal(clock.currentPosition, 4500)
clock.currentPosition = 59_800
api.updateTime.call(clock, 1000)
assert.equal(clock.currentPosition, 60_000)
assert.equal(clock.label, "01:00")
clock.currentTrack = { length: Number.MAX_SAFE_INTEGER, isStream: true }
api.updateTime.call(clock)
assert.equal(clock.label, "∞")

const searchInput = Object.assign(new EventTarget(), { value: "", focus() {} })
const searchSubmit = new EventTarget()
const searchElements = {
    "search-query": searchInput, "search-submit": searchSubmit,
    "search-close": new EventTarget(), "search-message": {}, "result-count": {}, "add-all-tracks-btn": new EventTarget(),
    "search-result-tracks": Object.assign(new EventTarget(), { replaceChildren() {} }),
}
const searchRequests = []
const searchPlayer = { socket: { socket: { readyState: 1 } }, selectedBot: "bot", send: request => searchRequests.push(request) }
let searchResultsVisible = false
Object.assign(context, {
    document: Object.assign(new EventTarget(), { getElementById: id => searchElements[id] }),
    WebSocket: { OPEN: 1 }, setTimeout, clearTimeout,
    $: selector => selector === ".search-result" ? {
        css: (_, display) => { searchResultsVisible = display === "flex" },
        hide: () => { searchResultsVisible = false },
    } : { show() {}, hide() {}, fadeOut() {}, fadeIn() {} },
})
localeTexts.search = { results: "Results", loading: "Searching" }
const search = new api.DashboardSearch(searchPlayer)

const setSearchInput = value => {
    searchInput.value = value
    searchInput.dispatchEvent(new Event("input"))
}
const submitSearch = () => searchSubmit.dispatchEvent(new Event("click"))
setSearchInput("Daft Punk")
submitSearch()
setSearchInput("Faithless")
assert.equal(searchResultsVisible, true)
submitSearch()
setSearchInput("")
assert.equal(searchResultsVisible, false)
submitSearch()
setSearchInput("https://open.spotify.com/track/1testTrack")
submitSearch()
assert.deepEqual(searchRequests.map(({ query, source }) => ({ query, source })), [
    { query: "Daft Punk", source: "all" },
    { query: "Faithless", source: "all" },
    { query: "https://open.spotify.com/track/1testTrack", source: "all" },
])
setSearchInput("")

// A query typed before the bot is ready should run exactly once after discovery.
const joined = []
const fakePlayer = Object.assign(searchPlayer, {
    selectedBot: null, bots: new Map(), updateSelectedBot: api.selectBot, search,
    currentRadioStation: api.Player.prototype.currentRadioStation,
    updateSelectedBotView() {}, send: msg => joined.push(msg),
})
const previousJQuery = context.$
context.$ = selector => selector === ".bot-selection .selected .left" ? { html() {} } : previousJQuery(selector)
Object.defineProperty(context, "localStorage", { get() { throw new Error("storage disabled") } })
setSearchInput("Lady")
submitSearch()
setSearchInput("Lady Gaga")
submitSearch()
assert.equal(joined.length, 0)
const available = {botId: "123456789012345679", botName: "Test"}
api.initBot(fakePlayer, available)
api.initBot(fakePlayer, available)
assert.equal(fakePlayer.selectedBot.id, available.botId)
assert.deepEqual(joined.map(msg => msg.op), ["updateSelectedBot", "getTracks"])
assert.equal(joined[1].query, "Lady Gaga")
setSearchInput("")
fakePlayer.selectedBot = null
setSearchInput("Cancelled")
submitSearch()
search.close()
api.initBot(fakePlayer, available)
assert.equal(joined.filter(msg => msg.op === "getTracks").length, 1)
setSearchInput("")

const botLabel = { markup: "", html(markup) { this.markup = markup } }
const botToggle = { hidden: true, expanded: "false" }
const botOptions = { hidden: true, markup: [] }
const botSelectionElements = {
    ".bot-selection .selected .left": botLabel,
    ".bot-selection .bot-toggle": {
        prop(name, value) { if (value === undefined) return botToggle[name]; botToggle[name] = value },
        attr(name, value) { if (name === "aria-expanded") botToggle.expanded = value },
    },
    ".bot-selection .options": {
        prop(name, value) { botOptions[name] = value },
        empty() { botOptions.markup = [] },
        append(markup) { botOptions.markup.push(markup) },
    },
}
context.$ = selector => botSelectionElements[selector] ?? { text() {}, prop() {} }
context.updateWarningBar = () => {}
context.changePage = () => {}
context.WebSocket = class { close() {} }
context.window = { addEventListener() {} }
const botRequests = []
const botPlayer = Object.assign(Object.create(api.Player.prototype), {
    bots: new Map(), selectedBot: null, send: payload => botRequests.push(payload), init() {},
})
const firstBot = { botId: "123456789012345679", botName: "First bot", botAvatar: "/static/img/first.png" }
const secondBot = { botId: "123456789012345680", botName: "Second bot", botAvatar: "/static/img/second.png" }
api.initBot(botPlayer, firstBot)
assert.match(botLabel.markup, /<img[^>]+first\.png[^>]+><p>First bot<\/p>/)
assert.equal(botToggle.hidden, true, "one bot should have no disclosure button")
botPlayer.setBotOptionsExpanded(true)
assert.equal(botToggle.expanded, "false", "hovering a single bot should not open an empty list")
assert.equal(botOptions.hidden, true)
assert.equal(botOptions.markup.length, 0)
api.initBot(botPlayer, secondBot)
assert.equal(botToggle.hidden, false, "two bots should expose the switcher")
assert.equal(botOptions.markup.length, 1)
assert.match(botOptions.markup[0], /<button[^>]+data-id="123456789012345680"/)
botPlayer.setBotOptionsExpanded(true)
assert.equal(botToggle.expanded, "true")
assert.equal(botOptions.hidden, false)
botPlayer.updateSelectedBot(secondBot.botId)
assert.match(botLabel.markup, /<p>Second bot<\/p>/)
assert.match(botOptions.markup[0], />First bot<\/span>/)
assert.deepEqual(botRequests.map(({ botId }) => botId), [firstBot.botId, secondBot.botId])

const botSocket = new api.Socket(botPlayer, "wss://panel.example.test/ws_user")
botSocket.connect()
botSocket.disconnect()
assert.equal(botPlayer.selectedBot, null)
assert.equal(botPlayer.bots.size, 0)
assert.doesNotMatch(botLabel.markup, /<img|Second bot/)
assert.equal(botToggle.hidden, true)
assert.equal(botToggle.expanded, "false")
assert.equal(botOptions.hidden, true)
assert.equal(botOptions.markup.length, 0)

api.initBot(botPlayer, firstBot)
assert.equal(botToggle.hidden, true, "reconnecting a single bot should not keep stale options")
api.closeBot(botPlayer, {})
assert.equal(botPlayer.selectedBot, null)
assert.equal(botPlayer.bots.size, 0)
assert.doesNotMatch(botLabel.markup, /<img|First bot/)
assert.equal(botOptions.hidden, true)
context.$ = previousJQuery

const radioList = { innerHTML: "" }
const radioStatus = {
    hidden: true, textContent: "",
    replaceChildren() { this.textContent = "" },
    append(label) { this.textContent += label.textContent },
}
Object.assign(context.document, {
    getElementById: id => ({ "radio-stations": radioList, "radio-status": radioStatus })[id],
    createElement: () => ({}),
})
Object.assign(localeTexts.radio, { connecting: "Connecting", empty: "No stations", noMatches: "No matches" })
Object.assign(localeTexts.context, { addToQueue: "Add to queue" })
localeTexts.live = "Live"
const radioPlayer = Object.assign(Object.create(api.Player.prototype), {
    bots: new Map(), selectedBot: null, send() {},
})
context.$ = selector => botSelectionElements[selector] ?? { text() {}, prop() {} }
radioPlayer.library = new api.DashboardLibrary(radioPlayer)
radioPlayer.library.loadHistory = () => {}
radioPlayer.library.radioCountryNames = new Intl.DisplayNames(["en"], { type: "region" })
radioPlayer.updateTrackDetails = () => {}
const radioStations = [
    { id: "jazz", name: "Jazz & News", genre: "Jazz", logo: "https://example.test/jazz.png", trackId: "radio-encoded-jazz" },
    { id: "pop", name: "Pop <Radio>", genre: "Pop", logo: "http://example.test/logo.png", trackId: "radio-encoded-pop", country: "PL" },
    { id: "soul", name: "Soul Studio", genre: "Soul", logo: "", trackId: "radio-encoded-soul", country: "US", custom: true },
    { id: "chanson", name: "Chanson Paris", genre: "Chanson", trackId: "radio-encoded-chanson", country: "FR" },
    { id: "broken", name: "No track", genre: "Pop", logo: null },
]
api.initBot(radioPlayer, { ...firstBot, radioStations })
assert.match(radioList.innerHTML, /class="card" data-id="radio-encoded-jazz" data-type="track" data-play-on-click/)
assert.match(radioList.innerHTML, /role="button" tabindex="0" aria-label="Add to queue · Jazz &amp; News"/)
assert.match(radioList.innerHTML, /class="thumbnail"[\s\S]*play_circle/)
assert.match(radioList.innerHTML, /Jazz &amp; News/)
assert.match(radioList.innerHTML, /Pop &lt;Radio&gt;/)
assert.match(radioList.innerHTML, /src="https:\/\/example\.test\/jazz\.png"[^>]+referrerpolicy="no-referrer"/)
assert.match(radioList.innerHTML, /class="radio-cover"[^>]*>PR<\/div>/)
assert.match(radioList.innerHTML, /class="description">Poland · Pop<\/p>/)
assert.match(radioList.innerHTML, /aria-description="United States · Soul"/)
assert.doesNotMatch(radioList.innerHTML, /http:\/\/example|notFound\.png|No track|data-radio-type/)
assert.equal(radioStatus.hidden, true)
assert.doesNotMatch(api.buildTrackCardHtml(track), /data-play-on-click/)
const liveTrack = { ...track, isStream: true, length: Number.MAX_SAFE_INTEGER }
assert.match(api.buildTrackRowHtml(1, liveTrack), /<p>Live<\/p>/)
assert.doesNotMatch(api.buildQueueTrackHtml(liveTrack), /\d{6,}:/)
radioPlayer.library.radioFilter = "US"
radioPlayer.library.renderRadioStations()
assert.match(radioList.innerHTML, /Soul Studio/)
assert.doesNotMatch(radioList.innerHTML, /Jazz &amp; News|Chanson Paris|Pop &lt;Radio&gt;/)
radioPlayer.library.radioFilter = "international"
radioPlayer.library.radioSearch = "France chanson"
radioPlayer.library.renderRadioStations()
assert.match(radioList.innerHTML, /Chanson Paris/)
assert.doesNotMatch(radioList.innerHTML, /Jazz &amp; News|Soul Studio|Pop &lt;Radio&gt;/)
radioPlayer.library.radioSearch = "No station"
radioPlayer.library.renderRadioStations()
assert.equal(radioStatus.textContent, "No matches")
api.closeBot(radioPlayer, {})
assert.equal(radioList.innerHTML, "")
assert.equal(radioStatus.textContent, "Connecting")
api.initBot(radioPlayer, { ...firstBot, radioStations })
assert.equal(radioStatus.textContent, "No matches", "reconnect keeps the active search")
radioPlayer.library.radioFilter = "custom"
radioPlayer.library.radioSearch = ""
radioPlayer.library.renderRadioStations()
assert.match(radioList.innerHTML, /Soul Studio/)
api.updateRadioStations(radioPlayer, { radioStations: [radioStations[3]] })
assert.equal(radioStatus.textContent, "No matches", "catalog broadcasts refresh the current view")
api.updateRadioStations(radioPlayer, { radioStations: [] })
assert.equal(radioStatus.textContent, "No stations")
context.$ = previousJQuery

const utf = text => Buffer.concat([Buffer.from([0, Buffer.byteLength(text)]), Buffer.from(text)])
const optional = text => text ? Buffer.concat([Buffer.of(1), utf(text)]) : Buffer.of(0)
const artistIdentifier = "A1B2C3D4E5F6G7H8I9J0K1"
const differentIdentifier = "L2M3N4O5P6Q7R8S9T0U1V2"
const artistPicture = "https://i.scdn.co/image/ab6761610000e5ebcafebabe"
const albumCover = "https://i.scdn.co/image/ab67616d0000b273cafebabe"
const artistPage = "https://open.spotify.com/artist/1testArtist"
const encodedSpotify = (identifier, picture) => Buffer.concat([
    Buffer.of(64, 0, 0, 0, 3), utf("Radio"), utf("Artist"), Buffer.alloc(8), utf(identifier),
    Buffer.of(0), optional(null), optional(albumCover), optional(null), utf("spotify"),
    optional(null), optional(null), optional(artistPage), optional(picture), optional(null),
    Buffer.of(0), Buffer.alloc(8),
]).toString("base64")
const sent = []
const portraitContainer = { hidden: true, children: [], replaceChildren(...children) { this.children = children } }
const bounds = { startMs: 900, endMs: 3500, isSeekable: false }
const clip = api.decodeQueueTrack(encodedSpotify(artistIdentifier), null, bounds)
assert.equal(clip.startMs, 900)
assert.equal(clip.endMs, 3500)
assert.equal(clip.isSeekable, false)
assert.equal(api.decodeQueueTrack(encodedSpotify(artistIdentifier)).startMs, undefined)
const participant = { currentTrack: api.decode(encodedSpotify(artistIdentifier)), selectedBot: {}, send: msg => sent.push(msg) }
const artistPortrait = new api.CurrentArtistPortrait(participant, portraitContainer)
participant.artistPortrait = artistPortrait
assert.equal(participant.currentTrack.artistUrl, artistPage)
artistPortrait.update()
artistPortrait.update()
assert.equal(sent.length, 1)
assert.equal(sent[0].callback, "current-artist")
assert.equal(sent[0].query, `https://open.spotify.com/track/${artistIdentifier}`)
artistPortrait.receive([encodedSpotify(differentIdentifier, artistPicture)])
artistPortrait.receive([encodedSpotify(artistIdentifier, "https://invalid.example/image/abc")])
artistPortrait.receive(["broken"])
assert.equal(portraits.length, 0)
api.getTracks(participant, { callback: "current-artist", tracks: [encodedSpotify(artistIdentifier, artistPicture)] })
assert.equal(portraits[0].src, artistPicture)
assert.equal(portraitContainer.hidden, true)
portraits[0].onload()
assert.equal(portraitContainer.children[0], portraits[0])
assert.equal(portraitContainer.hidden, false)
assert.equal(participant.currentTrack.artworkUrl, albumCover)

participant.currentTrack = api.decode(encodedSpotify(differentIdentifier, artistPicture + "2"))
artistPortrait.update()
assert.equal(sent.length, 1)
assert.equal(portraitContainer.hidden, true)
portraits[1].onerror()
artistPortrait.update()
assert.equal(portraits.length, 2)
assert.equal(portraitContainer.hidden, true)
assert.equal(participant.currentTrack.artworkUrl, albumCover)

const failedIdentifier = "A1B2C3D4E5F6G7H8I9J0K2"
participant.currentTrack = api.decode(encodedSpotify(failedIdentifier))
artistPortrait.update()
artistPortrait.receive([])
artistPortrait.update()
assert.equal(sent.length, 2)
participant.currentTrack = null
artistPortrait.update()
participant.currentTrack = api.decode(encodedSpotify(failedIdentifier))
artistPortrait.update()
assert.equal(sent.length, 3)
console.log("Renderowanie metadanych, okładek, tekstów utworów i portretów Spotify OK")

require("./check-search-load.cjs")
require("./check-library.cjs")
require("./check-diagnostics.cjs")
require("./check-dj-console.cjs")
require("./check-dj-layout.cjs")
require("./check-dj-scratch.cjs")
require("./check-dj-tuning.cjs")
require("./check-volume.cjs")
require("./test-radio.cjs")
