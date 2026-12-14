const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const { test } = require("node:test")
const vm = require("node:vm")

const source = fs.readFileSync(path.join(__dirname, "../src/dashboard/assets/js/search.js"), "utf8")
const spotifySource = fs.readFileSync(path.join(__dirname, "../src/dashboard/assets/js/spotify-import.js"), "utf8")
const utilsSource = fs.readFileSync(path.join(__dirname, "../src/dashboard/assets/js/utils.js"), "utf8")

function dashboard(t, spotifyIdsByTrack = new Map()) {
    t.mock.timers.enable({ apis: ["setTimeout", "Date"] })
    const requests = []
    const input = Object.assign(new EventTarget(), { value: "", focus() {} })
    function classList() {
        const values = new Set()
        return { add: name => values.add(name), remove: name => values.delete(name) }
    }
    const queueTarget = { classList: classList(), contains: target => target === queueTarget }
    const searchTarget = { classList: classList() }
    const modalTarget = { closest: selector => selector.includes("input") ? modalTarget : null }
    let activeModal = false
    const submit = new EventTarget()
    const rows = []
    const toasts = []
    const dialogs = []
    const refreshedPlaylists = []
    const displayedTrackIds = ["encoded+first", "później/", "third=="]
    let activeMenuItem = true
    const playlistStatus = element()
    const playlistSelection = element()
    const playlistRows = tracks => tracks.map((id, index) => {
        const input = { value: String(index), checked: false }
        return { dataset: { id, spotifyTrackId: spotifyIdsByTrack.get(id) }, querySelector: () => input }
    })
    let rowsForPlaylist = playlistRows(displayedTrackIds)
    let nextTrackIds
    let playlistPage = {
        dataset: { id: "203" }, style: { display: "block" }, scrollTop: 16,
        querySelector: selector => selector === ".playlist-add-selected" ? playlistSelection : playlistStatus,
        querySelectorAll(selector) {
            if (selector === ".playlist-track-choice:checked") {
                return rowsForPlaylist.map(row => row.querySelector()).filter(input => input.checked)
            }
            return rowsForPlaylist
        },
        set outerHTML(html) {
            rowsForPlaylist = playlistRows(nextTrackIds)
            playlistPage = { ...playlistPage, style: {}, html }
        },
    }
    function element() {
        return Object.assign(new EventTarget(), {
            children: [], textContent: "", hidden: false, disabled: false, attrs: new Map(), dataset: {},
            setAttribute(key, value) { this.attrs.set(key, value) },
            getAttribute(key) { return this.attrs.get(key) ?? null },
            querySelector(selector) { return this.children.find(child => child.type === "checkbox") ?? null },
            append(...children) { this.children.push(...children) },
            replaceChildren() { this.children.length = 0 },
            querySelectorAll() { return this.children.map(row => row.children[0]).filter(input => input.checked) },
            click() { if (!this.disabled) this.dispatchEvent(new Event("click")) },
        })
    }
    const dialogTemplate = { content: { firstElementChild: { cloneNode() {
        const fields = Object.fromEntries(["title", "state", "tracks", "retry", "close", "cancel", "save", "queue-all",
            "queue-selected", "people"].map(name => [name, element()]))
        return Object.assign(element(), {
            fields,
            querySelector: selector => fields[selector.slice("#spotify-import-".length)],
            showModal() { this.open = true },
            close() { this.open = false },
            remove() { dialogs.splice(dialogs.indexOf(this), 1) },
            cancelWithEscape() { this.dispatchEvent(new Event("cancel", { cancelable: true })) },
        })
    } } } }
    const elements = {
        "search-query": input, "search-submit": submit, "search-close": new EventTarget(),
        "search-message": {}, "result-count": {}, "add-all-tracks-btn": element(),
        "playback-queue-panel": queueTarget, "search-bar": searchTarget,
        "spotify-import-template": dialogTemplate,
        "search-result-tracks": Object.assign(new EventTarget(), {
            children: rows,
            replaceChildren() { rows.length = 0 },
            insertAdjacentHTML(position, html) { rows.push(html) },
        }),
    }
    const view = { show() {}, hide() {}, css() {} }
    const player = {
        socket: { socket: { readyState: 1 } }, selectedBot: { id: "bot-a" }, userId: "123",
        playlists: {
            "203": { type: "link", uri: "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M", name: "<Saved>", syncedAt: 1_800_000_000 },
            "204": { type: "link", name: "Linked" },
            "200": { type: "playlist", name: "Favourite", tracks: ["third==", "encoded+first", "później/"] },
        },
        tm: { showToast: (...args) => toasts.push(args) },
        send: data => requests.push(data),
        updatePlaylistSelector() { refreshedPlaylists.push(Object.keys(this.playlists)); activeMenuItem = false },
        updateCurrentQueuePos() {},
    }
    const query = value => {
        input.value = value
        input.dispatchEvent(new Event("input"))
    }
    const enter = () => input.dispatchEvent(Object.assign(new Event("keydown"), { key: "Enter" }))
    const activateResult = ({ trackAction = false } = {}) => {
        const event = new Event("click", { cancelable: true })
        Object.defineProperty(event, "target", {
            value: { closest: selector => selector === ".track-actions" ? trackAction || null : rows[0] },
        })
        elements["search-result-tracks"].dispatchEvent(event)
        return event
    }
    const document = Object.assign(new EventTarget(), {
            getElementById: id => {
                if (id === "playlist-page-203" || id === "playlist-page-200") return playlistPage
                if (id === "menu-playlist-page-203") return { classList: { add: () => { activeMenuItem = true } } }
                return elements[id]
            },
            querySelector: selector => selector.includes("modal-background") ? (activeModal ? {} : null) :
                (activeMenuItem ? { id: "menu-playlist-page-203" } : null),
            createElement: element,
        body: { append: dialog => dialogs.push(dialog) },
    })
    const DashboardSearch = vm.runInNewContext([utilsSource, spotifySource, source, "DashboardSearch"].join("\n"), {
        document,
        WebSocket: { OPEN: 1 },
        TextEncoder, URL,
        $: () => view,
        crypto: require("node:crypto").webcrypto,
        setTimeout: (...args) => setTimeout(...args),
        clearTimeout: id => clearTimeout(id),
        performance: { now: () => Date.now() },
        localeTexts: {
            ipcRateLimited: "Too many requests in the dashboard. Try again in a few seconds.",
            trackActions: { youtube: "Open on YouTube", copySong: "Copy artist and title" },
            search: { results: "Results", loading: "Searching", empty: "No tracks", sourceError: "{0}: {1}",
                queueUnconfirmed: "Check the queue before retrying.", queueBusy: "Wait for the current track.",
                errors: { SEARCH_TIMEOUT: "Retry" } },
            cancel: "Cancel",
            spotifyImport: {
                addSelectedCount: "Add selected to queue ({0})",
                close: "Close", owner: "Spotify owner", importedBy: "Imported by",
                unknown: "Unknown", queueSuccess: "Added to the queue: {0}; skipped {1}.",
                saveSuccess: "Playlist saved: {0}; skipped {1}.",
                loading: "Importing…", previewLoading: "Loading preview…",
                queueLoading: "Adding tracks to the queue…",
                previewReady: "Available {0}; skipped {1}.", syncLoading: "Synchronizing…", syncSuccess: "Synchronized {0}; skipped {1}.",
                errors: {
                    SPOTIFY_IMPORT_TIMEOUT: "Import did not finish in time.",
                    SPOTIFY_IMPORT_UNAVAILABLE: "Check the destination before retrying.",
                    SPOTIFY_IMPORT_FAILED: "Could not import the playlist.",
                    SPOTIFY_IMPORT_RATE_LIMIT: "Try again later.",
                },
            },
            resultsFoundCount: "Found",
        },
        decode: title => ({ title, author: "Artist", source: "youtube", length: 60_000 }),
        buildPlaylistHtml: (_id, playlist) => {
            nextTrackIds = playlist.tracks
            return playlist.name
        },
    })
    const search = new DashboardSearch(player)
    const result = (data = {}, requestId = requests.at(-1)?.requestId) =>
        search.receive({ requestId, tracks: [], errors: {}, ...data })
    const drag = (type, { data = {}, onQueue = false, inModal = false, ...props } = {}) => {
        const event = Object.assign(new Event(type, { cancelable: true }), {
            dataTransfer: { types: Object.keys(data), getData: key => data[key] ?? "", dropEffect: "none" },
            ...props,
        })
        Object.defineProperty(event, "target", { value: inModal ? modalTarget : onQueue ? queueTarget : searchTarget })
        document.dispatchEvent(event)
        return event
    }
    return {
        player, requests, query, enter, submit: () => submit.dispatchEvent(new Event("click")), rows, result, activateResult,
        dialogs, search, toasts, refreshedPlaylists, playlistPage: () => playlistPage, activeMenu: () => activeMenuItem,
        searchMessage: () => elements["search-message"].textContent, searchValue: () => input.value,
        playlistStatus, playlistSelection, playlistRows: () => rowsForPlaylist,
        selectSaved: () => search.spotify.savedSelectionChanged(playlistPage),
        addAll: () => elements["add-all-tracks-btn"].click(), drag, openModal: () => { activeModal = true },
        queueAdded: (tracks, requesterId = player.userId) => search.selectionAdded?.({ requesterId, tracks }),
        preview(name = "<Spotify playlist>", metadata = {}) {
            search.spotify.receive({
                status: "spotifyPreview", userId: player.userId, requestId: requests.at(-1).requestId,
                previewId: "a".repeat(32), name, tracks: ["First", "Second", "Third", "Fourth"], skipped: 2, ...metadata,
            })
        },
    }
}

test("an action next to a search result leaves the search and queue alone", t => {
    const { activateResult, requests, query, enter, result, searchValue } = dashboard(t)
    query("Artist and title")
    enter()
    result({ tracks: ["Result one"] })
    const activation = activateResult({ trackAction: true })
    assert.equal(activation.defaultPrevented, false, "the external link keeps native navigation")
    assert.equal(requests.filter(request => request.op === "addTracks").length, 0)
    assert.equal(searchValue(), "Artist and title")
    activateResult()
    const queueRequest = requests.find(request => request.op === "addTracks")
    assert.deepEqual(Array.from(queueRequest.tracks), ["Result one"])
})

test("auto-suggest sends only the settled GTA 6 query across ordinary typing pauses", t => {
    const { requests, query } = dashboard(t)
    query("gt")
    t.mock.timers.tick(850)
    query("gta")
    t.mock.timers.tick(600)
    query("gta 6")
    t.mock.timers.tick(850)
    t.diagnostic("Dashboard getTracks calls: " + JSON.stringify(requests.map(request => request.query)))
    assert.deepEqual(requests.map(({ query, source }) => ({ query, source })), [{ query: "gta 6", source: "all" }])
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

const spotifyId = "37i9dQZF1DXcBWIGoYBM5M"
const spotifyLink = `https://open.spotify.com/playlist/${spotifyId}`
const trackId = "4uLU6hMCjMI75M1A2tKUQC"
const trackLink = `https://open.spotify.com/track/${trackId}`

test("an external Spotify URI immediately opens ordinary track search without navigating or adding", t => {
    const { drag, requests, rows, result, searchValue } = dashboard(t)
    const drop = drag("drop", { data: { "text/uri-list": `# Spotify\r\nspotify:track:${trackId}\r\n` } })
    assert.equal(drop.defaultPrevented, true)
    assert.equal(searchValue(), trackLink)
    assert.equal(requests[0].query, trackLink)
    result({ tracks: ["Result"] })
    t.mock.timers.tick(850)
    assert.equal(rows.length, 1)
    assert.deepEqual(requests.map(request => request.op), ["getTracks"])
})

test("a Spotify track on the queue is appended once and clears only after the requester's matching add event", t => {
    const { drag, requests, result, queueAdded, searchValue } = dashboard(t)
    const drop = () => drag("drop", { onQueue: true, data: {
        "text/plain": `Track title\nhttps://open.spotify.com/intl-pl/embed/track/${trackId}?si=x`,
    } })
    drop()
    drop()
    const requestId = requests[0]?.requestId
    result({ tracks: ["Resolved"] }, requestId)
    result({ tracks: ["Resolved"] }, requestId)
    drop()
    assert.deepEqual(requests.map(({ op, type, tracks }) => ({ op, type, tracks: tracks && Array.from(tracks) })), [
        { op: "getTracks", type: undefined, tracks: undefined },
        { op: "addTracks", type: "addToQueue", tracks: ["Resolved"] },
    ])
    queueAdded(["Resolved"], "456")
    queueAdded(["Other"])
    assert.equal(searchValue(), trackLink)
    queueAdded(["Resolved"])
    assert.equal(searchValue(), "")
})

test("an ordinary result selection keeps the query after a failed attempt and clears it after a retry is confirmed", t => {
    const { query, enter, result, addAll, requests, searchValue, searchMessage, queueAdded } = dashboard(t)
    query("Piano")
    enter()
    result({ tracks: ["First", "Second"] })
    addAll()
    t.mock.timers.tick(30_000)
    assert.equal(searchValue(), "Piano")
    assert.equal(searchMessage(), "Check the queue before retrying.")
    addAll()
    assert.deepEqual(requests.map(request => request.op), ["getTracks", "addTracks", "addTracks"])
    queueAdded(["First", "Second"])
    assert.equal(searchValue(), "")
})

test("a second direct drop reports the busy queue without replacing the first track", t => {
    const { drag, requests, result, toasts } = dashboard(t)
    const drop = link => drag("drop", { onQueue: true, data: { "text/plain": link } })
    drop(trackLink)
    drop(spotifyLink)
    assert.deepEqual(requests.map(request => request.query), [trackLink])
    assert.deepEqual(toasts, [["info", "Wait for the current track."]])
    result({ tracks: ["Resolved"] })
    assert.equal(requests[1].op, "addTracks")
})

test("a drop onto an open playlist form stays with the form", t => {
    const { drag, requests, searchValue, openModal } = dashboard(t)
    openModal()
    const dropped = drag("drop", { inModal: true, data: { "text/uri-list": spotifyLink } })
    assert.equal(dropped.defaultPrevented, false)
    assert.equal(requests.length, 0)
    assert.equal(searchValue(), "")
})

test("queue confirmations and playlist imports preserve a newer search", t => {
    const { drag, result, query, dialogs, player, preview, search, searchValue, requests, queueAdded } = dashboard(t)
    drag("drop", { onQueue: true, data: { "text/plain": trackLink } })
    assert.equal(requests.length, 1)
    result({ tracks: ["Resolved"] })
    query("New track")
    queueAdded(["Resolved"])
    assert.equal(searchValue(), "New track")
    query(spotifyLink)
    preview()
    dialogs[0].fields["queue-all"].click()
    query("Newer still")
    search.spotify.receive({ status: "spotifyImported", userId: player.userId, playlistId: "queue",
        requestId: requests.at(-1).requestId, count: 4, skipped: 0 })
    assert.equal(searchValue(), "Newer still")
})

test("a failed track lookup on the queue leaves the link available for ordinary search", t => {
    const { drag, result, requests, searchValue, searchMessage, enter } = dashboard(t)
    drag("drop", { onQueue: true, data: { "text/plain": trackLink } })
    result({ errors: { spotify: "SEARCH_TIMEOUT" } })
    assert.equal(searchValue(), trackLink)
    assert.equal(searchMessage(), "Spotify: Retry")
    enter()
    result({ tracks: ["Resolved"] })
    assert.deepEqual(requests.map(request => request.op), ["getTracks", "getTracks"])
})

test("a playlist drop on the queue opens one preview and clears only after a successful import", t => {
    const { drag, requests, dialogs, player, preview, search, searchValue } = dashboard(t)
    const drop = () => drag("drop", { onQueue: true, data: { "text/plain": `spotify:playlist:${spotifyId}` } })
    drop()
    assert.equal(searchValue(), spotifyLink)
    assert.deepEqual(requests.map(request => request.type), ["previewSpotify"])
    dialogs[0].fields.cancel.click()
    assert.equal(searchValue(), spotifyLink)
    assert.equal(requests.length, 1)
    drop()
    preview()
    dialogs[0].fields["queue-all"].click()
    assert.equal(searchValue(), spotifyLink)
    search.spotify.receive({ status: "spotifyImported", userId: player.userId, playlistId: "queue",
        requestId: requests.at(-1).requestId, count: 4, skipped: 0 })
    assert.equal(searchValue(), "")
    assert.deepEqual(requests.map(request => request.type), ["previewSpotify", "previewSpotify", "importSpotify"])
})

test("internal drags and file drags retain their handlers while foreign URL drops never navigate", t => {
    const { drag, requests, searchValue } = dashboard(t)
    const external = { data: { "text/uri-list": trackLink } }
    drag("dragstart", external)
    assert.equal(drag("drop", external).defaultPrevented, false)
    drag("dragend", external)
    assert.equal(drag("drop", { data: { Files: "", "text/uri-list": trackLink } }).defaultPrevented, false)
    assert.equal(drag("drop", { data: { "text/uri-list": "https://open.spotify.com.example/track/" + trackId } }).defaultPrevented, true)
    assert.equal(requests.length, 0)
    assert.equal(searchValue(), "")
})

test("search reports the dashboard limit code and reference and can be retried", t => {
    const { query, enter, result, requests, searchMessage } = dashboard(t)
    const reference = "c".repeat(32)
    query("Piano")
    enter()
    result({ errors: { query: "IPC_REQUEST_RATE_LIMITED", youtube: "SEARCH_TIMEOUT" }, errorIds: { query: reference } })
    assert.equal(searchMessage(), `Too many requests in the dashboard. Try again in a few seconds. (IPC_REQUEST_RATE_LIMITED · ${reference})\nYouTube: Retry`)
    enter()
    assert.equal(requests.length, 2)
})

test("Spotify preview shows the dashboard limit separately from the Spotify API limit", t => {
    const { query, requests, dialogs, player, search } = dashboard(t)
    query(spotifyLink)
    search.spotify.receive({
        status: "spotifyError", code: "IPC_REQUEST_RATE_LIMITED", userId: player.userId,
        requestId: requests[0].requestId, reference: "c".repeat(32),
    })
    assert.equal(dialogs[0].fields.state.textContent,
        `Too many requests in the dashboard. Try again in a few seconds. (IPC_REQUEST_RATE_LIMITED · ${"c".repeat(32)})`)
    assert.equal(dialogs[0].fields.retry.hidden, false)
})

test("recognized Spotify playlists request only a canonical preview before a choice", t => {
    const { dialogs, requests, query, enter } = dashboard(t)
    const links = [spotifyLink, `https://open.spotify.com/intl-pl/embed/playlist/${spotifyId}?si=x`,
        `https://open.spotify.com/embed/playlist/${spotifyId}`, `spotify:playlist:${spotifyId}`,
        `https://www.open.spotify.com/playlist/${spotifyId}`, `open.spotify.com/playlist/${spotifyId}`,
        `https://open.spotify.com/user/old%20name/playlist/${spotifyId}`]
    for (const [index, link] of links.entries()) {
        query(link)
        assert.equal(dialogs.length, 1)
        enter()
        t.mock.timers.tick(850)
        assert.equal(requests.length, index + 1)
        assert.equal(requests[index].op, "updatePlaylist")
        assert.equal(requests[index].type, "previewSpotify")
        assert.equal(requests[index].query, spotifyLink)
        dialogs[0].cancelWithEscape()
        assert.equal(dialogs.length, 0)
        t.mock.timers.tick(850)
        assert.equal(requests.length, index + 1)
    }
})

test("Spotify-like links outside the playlist format still use the ordinary search", t => {
    const { dialogs, requests, query, enter } = dashboard(t)
    for (const link of [`https://open.spotify.com.example/playlist/${spotifyId}`,
        `https://open.spotify.com/playlist/${spotifyId}/extra`, "spotify:playlist:tooShort", "GTA 6"]) {
        query(link)
        enter()
        assert.equal(dialogs.length, 0)
        assert.equal(requests.at(-1).query, link)
        assert.equal(requests.at(-1).op, "getTracks")
    }
})

test("the close button and cancel discard late previews and never import", t => {
    const { dialogs, requests, query, enter, search } = dashboard(t)
    query(spotifyLink)
    for (const action of ["close", "cancel"]) {
        const dialog = dialogs[0]
        dialog.fields[action].click()
        search.spotify.receive({
            status: "spotifyPreview", userId: "123", requestId: requests.at(-1).requestId,
            name: "Late", previewId: "a".repeat(32), tracks: ["Late track"],
        })
        assert.equal(dialogs.length, 0)
        assert.equal(dialog.fields.tracks.children.length, 0)
        if (action === "close") enter()
    }
    assert.deepEqual(requests.map(request => request.type), ["previewSpotify", "previewSpotify"])
})

test("the preview exposes plain-text metadata and only sends the selected track indices", t => {
    const { dialogs, requests, query, preview } = dashboard(t)
    query(`https://open.spotify.com/intl-pl/embed/playlist/${spotifyId}?si=tracking`)
    assert.equal(dialogs.length, 1)
    const dialog = dialogs[0]
    dialog.fields.save.click()
    assert.equal(requests.length, 1)
    preview()
    assert.equal(dialog.fields.title.textContent, "<Spotify playlist>")
    assert.equal(dialog.fields.state.textContent, "Available 4; skipped 2.")
    dialog.fields["queue-selected"].click()
    assert.equal(requests.length, 1)
    dialog.fields.tracks.children[0].children[0].checked = true
    dialog.fields.tracks.children[3].children[0].checked = true
    dialog.fields.tracks.dispatchEvent(new Event("change"))
    dialog.fields["queue-selected"].click()
    dialog.fields["queue-selected"].click()
    assert.equal(requests.length, 2)
    const { requestId, indices, ...request } = requests[1]
    assert.ok(Number.isInteger(requestId) && requestId > 0 && requestId !== requests[0].requestId)
    assert.deepEqual(Array.from(indices), [0, 3])
    assert.deepEqual(request, {
        op: "addTracks", type: "importSpotify", playlistId: "queue", previewId: "a".repeat(32),
    })
})

test("the Spotify preview displays a safe owner link and the Discord account separately", t => {
    const { dialogs, query, preview } = dashboard(t)
    query(spotifyLink)
    preview("Playlist", { spotifyOwnerName: "<Owner>", spotifyOwnerUrl: "https://open.spotify.com/user/profile",
        importedByName: "<DJ>" })
    const people = dialogs[0].fields.people
    assert.match(people.innerHTML, /Spotify owner[\s\S]*href="https:\/\/open\.spotify\.com\/user\/profile"[^>]*>&lt;Owner&gt;<\/a>/)
    assert.match(people.innerHTML, /Imported by[\s\S]*&lt;DJ&gt;/)
})

test("Spotify import shows its selection count, locks duplicate submissions and confirms in the dialog", t => {
    const { dialogs, requests, query, preview, search } = dashboard(t)
    query(spotifyLink)
    preview()
    const dialog = dialogs[0]
    const selected = dialog.fields["queue-selected"]
    assert.equal(selected.textContent, "Add selected to queue (0)")
    dialog.fields.tracks.children[2].children[0].checked = true
    dialog.fields.tracks.dispatchEvent(new Event("change"))
    assert.equal(selected.textContent, "Add selected to queue (1)")
    selected.click()
    assert.equal(dialogs.length, 1)
    assert.equal(dialog.fields.state.textContent, "Adding tracks to the queue…")
    assert.equal(selected.disabled, true)
    assert.equal(dialog.fields["queue-all"].disabled, true)
    assert.equal(dialog.fields.save.disabled, true)
    selected.click()
    assert.equal(requests.length, 2)
    search.spotify.receive({ status: "spotifyImported", userId: "123", requestId: requests[1].requestId,
        playlistId: "queue", count: 1, skipped: 0 })
    assert.equal(dialog.fields.state.textContent, "Added to the queue: 1; skipped 0.")
    assert.equal(dialog.fields.cancel.textContent, "Close")
    dialog.fields.cancel.click()
    assert.equal(dialogs.length, 0)
})

test("saving a Spotify playlist uses its remote name and only applies a matching reply", t => {
    const { dialogs, requests, query, search, player, refreshedPlaylists, preview, toasts } = dashboard(t)
    query(spotifyLink)
    assert.equal(dialogs.length, 1)
    preview()
    dialogs[0].fields.save.click()
    const { requestId, ...request } = requests[1]
    assert.deepEqual(request, { op: "updatePlaylist", type: "importSpotify", playlistId: "new", previewId: "a".repeat(32) })
    const reply = {
        status: "spotifyImported", userId: "123", requestId, playlistId: "205",
        data: { type: "link", uri: spotifyLink, tracks: ["track"], name: "<Spotify playlist>" }, count: 1, skipped: 2,
    }
    search.spotify.receive({ ...reply, userId: "456" })
    search.spotify.receive({ ...reply, requestId: -1 })
    assert.equal(refreshedPlaylists.length, 0)
    search.spotify.receive(reply)
    assert.equal(refreshedPlaylists.length, 1)
    assert.deepEqual(player.playlists["205"], reply.data)
    assert.equal(dialogs[0].fields.state.textContent, "Playlist saved: 1; skipped 2.")
    assert.deepEqual(toasts, [["success", "Playlist saved: 1; skipped 2."]])
})

test("manual and automatic synchronization refresh the visible playlist without replacing its screen", t => {
    const { dialogs, requests, search, player, refreshedPlaylists, playlistPage, activeMenu, toasts } = dashboard(t)
    assert.ok(search.spotify)
    search.spotify.sync("203")
    search.spotify.sync("203")
    assert.equal(requests.length, 1)
    assert.equal(requests[0].type, "syncSpotify")
    assert.equal(requests[0].playlistId, "203")
    const reply = {
        status: "spotifyImported", userId: "123", requestId: requests[0].requestId, playlistId: "203",
        data: { type: "link", spotifyId, uri: spotifyLink, tracks: ["track"], name: "<Saved>" },
        count: 1, skipped: 2,
    }
    search.spotify.receive(reply)
    assert.equal(refreshedPlaylists.length, 1)
    assert.deepEqual(player.playlists["203"], reply.data)
    assert.equal(playlistPage().style.display, "block")
    assert.equal(playlistPage().scrollTop, 16)
    assert.equal(activeMenu(), true)
    assert.deepEqual(toasts, [["success", "Synchronized 1; skipped 2."]])
    search.spotify.receive({ status: "spotifySynced", playlistId: "203", data: { ...reply.data, name: "Automatic" } })
    assert.equal(player.playlists["203"].name, "Automatic")
    assert.equal(dialogs.length, 0)
    assert.equal(requests.length, 1)
    assert.equal(toasts.length, 1)
})

test("queue import delegates the queue update and surfaces a sanitized retryable error", t => {
    const { dialogs, requests, query, search, refreshedPlaylists, toasts, preview } = dashboard(t)
    query(spotifyLink)
    assert.equal(dialogs.length, 1)
    preview()
    dialogs[0].fields["queue-all"].click()
    assert.equal(requests[1].op, "addTracks")
    assert.equal(requests[1].playlistId, "queue")
    assert.equal(Object.hasOwn(requests[1], "indices"), false)
    const reply = { userId: "123", requestId: requests[1].requestId, playlistId: "queue" }
    search.spotify.receive({ ...reply, status: "spotifyError", code: "SPOTIFY_IMPORT_RATE_LIMIT", reference: "a".repeat(32) })
    assert.equal(refreshedPlaylists.length, 0)
    assert.deepEqual(toasts.pop(), ["error", `Try again later. (SPOTIFY_IMPORT_RATE_LIMIT · ${"a".repeat(32)})`])
    assert.match(dialogs[0].fields.state.textContent, /SPOTIFY_IMPORT_RATE_LIMIT/)
    dialogs[0].fields["queue-all"].click()
    search.spotify.receive({ ...reply, requestId: requests[2].requestId, status: "spotifyImported", count: 3, skipped: 0 })
    assert.equal(refreshedPlaylists.length, 0)
    assert.deepEqual(toasts.pop(), ["success", "Added to the queue: 3; skipped 0."])
})

test("synchronization keeps a selected recording when Spotify reorders tracks", t => {
    const { search, playlistRows, playlistSelection } = dashboard(t)
    playlistRows()[0].querySelector().checked = true
    playlistRows()[1].querySelector().checked = true
    search.spotify.receive({
        status: "spotifySynced", playlistId: "203",
        data: { type: "link", spotifyId, uri: spotifyLink, name: "Reordered",
            tracks: ["new", "third==", "encoded+first"], syncedAt: 1_800_000_001 },
    })
    assert.deepEqual(playlistRows().filter(row => row.querySelector().checked).map(row => row.dataset.id),
        ["encoded+first"])
    assert.equal(playlistSelection.textContent, "Add selected to queue (1)")
    assert.equal(playlistSelection.disabled, false)
})

test("Spotify sync keeps the selected occurrence when artwork changes and queues its new index", t => {
    const identifier = "3n3Ppam7vgaVa1iaRUc9Lp"
    const spotifyIdsByTrack = new Map(["encoded+first", "third==", "new-cover"].map(id => [id, identifier]))
    const { search, requests, playlistRows } = dashboard(t, spotifyIdsByTrack)
    playlistRows()[2].querySelector().checked = true
    search.spotify.receive({
        status: "spotifySynced", playlistId: "203",
        data: { type: "link", spotifyId, uri: spotifyLink, name: "Refreshed",
            tracks: ["new-cover", "new-cover", "p\u00f3\u017aniej/"], syncedAt: 1_800_000_001 },
    })

    const indices = playlistRows().flatMap(row => {
        const choice = row.querySelector()
        return choice.checked ? [Number(choice.value)] : []
    })
    assert.deepEqual(indices, [1])
    search.spotify.queuePlaylist("203", indices)
    const { requestId, ...operation } = requests[0]
    assert.deepEqual(operation, { op: "addTracks", type: "queuePlaylist", playlistId: "203",
        syncedAt: 1_800_000_001, indices: [1] })
})

test("queuing a saved playlist sends the selection and displayed synchronization version", t => {
    const { search, requests, toasts } = dashboard(t)
    search.spotify.queuePlaylist("203", [])
    search.spotify.queuePlaylist("203", [0, 3])
    search.spotify.queuePlaylist("203", [2])
    assert.equal(requests.length, 1)
    const { requestId, ...selected } = requests[0]
    assert.deepEqual(selected, { op: "addTracks", type: "queuePlaylist", playlistId: "203", syncedAt: 1_800_000_000, indices: [0, 3] })
    search.spotify.receive({ status: "spotifyImported", userId: "123", requestId, playlistId: "queue", count: 2, skipped: 0 })
    assert.deepEqual(toasts, [["success", "Added to the queue: 2; skipped 0."]])
    search.spotify.queuePlaylist("203")
    assert.equal(Object.hasOwn(requests[1], "indices"), false)
})

test("a saved playlist reports the pending selection and confirmed queue result in place", t => {
    const { search, requests, playlistSelection, playlistStatus, playlistRows } = dashboard(t)
    playlistRows()[1].querySelector().checked = true
    search.spotify.queuePlaylist("203", [1])
    assert.equal(playlistSelection.disabled, true)
    assert.equal(playlistSelection.getAttribute("aria-busy"), "true")
    assert.equal(playlistStatus.textContent, "Adding tracks to the queue…")
    search.spotify.receive({ status: "spotifyImported", userId: "123", requestId: requests[0].requestId,
        playlistId: "queue", count: 1, skipped: 0 })
    assert.equal(playlistSelection.disabled, false)
    assert.equal(playlistSelection.textContent, "Add selected to queue (1)")
    assert.equal(playlistSelection.getAttribute("aria-busy"), "false")
    assert.equal(playlistStatus.textContent, "Added to the queue: 1; skipped 0.")
})

test("changing the saved selection clears the previous queue result without clearing the choices", t => {
    const { search, requests, playlistSelection, playlistStatus, playlistRows, selectSaved } = dashboard(t)
    const [first, second] = playlistRows().map(row => row.querySelector())
    first.checked = second.checked = true
    selectSaved()
    search.spotify.queuePlaylist("203", [0, 1])
    search.spotify.receive({ status: "spotifyImported", userId: "123", requestId: requests[0].requestId,
        playlistId: "queue", count: 2, skipped: 0 })
    assert.equal(playlistStatus.hidden, false)
    first.checked = false
    selectSaved()
    assert.equal(playlistSelection.textContent, "Add selected to queue (1)")
    assert.equal(second.checked, true)
    assert.equal(playlistStatus.hidden, true)
})

test("a queue completion after a saved selection change stays visible in the toast only", t => {
    const { search, requests, playlistStatus, playlistRows, selectSaved, toasts } = dashboard(t)
    const [first, second] = playlistRows().map(row => row.querySelector())
    first.checked = true
    search.spotify.queuePlaylist("203", [0])
    second.checked = true
    selectSaved()
    assert.equal(playlistStatus.textContent, "Adding tracks to the queue…")
    search.spotify.receive({ status: "spotifyImported", userId: "123", requestId: requests[0].requestId,
        playlistId: "queue", count: 1, skipped: 0 })
    assert.equal(playlistStatus.hidden, true)
    assert.deepEqual(toasts, [["success", "Added to the queue: 1; skipped 0."]])
})

test("changing the saved selection leaves playlist synchronization feedback visible", t => {
    const { search, requests, playlistStatus, playlistRows, selectSaved } = dashboard(t)
    search.spotify.sync("203")
    search.spotify.receive({ status: "spotifyImported", userId: "123", requestId: requests[0].requestId,
        playlistId: "203", count: 2, skipped: 0,
        data: { type: "link", spotifyId, uri: spotifyLink, tracks: ["first", "second"], name: "Saved" } })
    playlistRows()[0].querySelector().checked = true
    selectSaved()
    assert.equal(playlistStatus.hidden, false)
    assert.equal(playlistStatus.textContent, "Synchronized 2; skipped 0.")
})

test("indices for a legacy online playlist use the last loaded track version", t => {
    const { search, requests, player } = dashboard(t)
    player.playlists["204"].tracksVersion = "a".repeat(64)
    search.spotify.queuePlaylist("204", [2])
    const { requestId, ...operation } = requests[0]
    assert.deepEqual(operation, { op: "addTracks", type: "queuePlaylist", playlistId: "204", indices: [2], tracksVersion: "a".repeat(64) })
    search.spotify.receive({ status: "spotifyImported", userId: "123", requestId, playlistId: "queue", count: 1, skipped: 0 })
    search.spotify.queuePlaylist("204")
    assert.equal(Object.hasOwn(requests[1], "tracksVersion"), false)
})

test("indices for Favourite include a SHA-256 version of the displayed order and are sent once", async t => {
    const { search, requests } = dashboard(t)
    const first = search.spotify.queuePlaylist("200", [1])
    search.spotify.queuePlaylist("200", [1])
    await first
    assert.equal(requests.length, 1)
    const { requestId, ...operation } = requests[0]
    const expectedVersion = require("node:crypto").createHash("sha256").update("encoded+first\0później/\0third==\0", "utf8").digest("hex")
    assert.deepEqual(operation, { op: "addTracks", type: "queuePlaylist", playlistId: "200", indices: [1], tracksVersion: expectedVersion })
})

test("an unsolicited response without a request ID is ignored when there is no draft", t => {
    const { search, requests, refreshedPlaylists } = dashboard(t)
    search.spotify.receive({ status: "spotifyImported", userId: "123" })
    assert.equal(requests.length, 0)
    assert.equal(refreshedPlaylists.length, 0)
})

test("timeout and disconnect end the current import without replaying it", t => {
    const { dialogs, requests, query, search, player, toasts, refreshedPlaylists, preview } = dashboard(t)
    query(spotifyLink)
    assert.equal(dialogs.length, 1)
    t.mock.timers.tick(60_000)
    assert.equal(dialogs[0].fields.state.textContent, "Import did not finish in time. (SPOTIFY_IMPORT_TIMEOUT)")
    dialogs[0].fields.retry.click()
    preview()
    dialogs[0].fields.save.click()
    player.socket.socket = null
    search.spotify.connectionChanged()
    search.spotify.receive({ status: "spotifyImported", requestId: requests[2].requestId, playlistId: "205", userId: "123" })
    assert.deepEqual(toasts.pop(), ["error", "Check the destination before retrying. (SPOTIFY_IMPORT_UNAVAILABLE)"])
    assert.equal(refreshedPlaylists.length, 0)
    player.socket.socket = { readyState: 1 }
    search.resume()
    assert.equal(requests.length, 3)
})
