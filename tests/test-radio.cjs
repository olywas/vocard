const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
const vm = require("node:vm")

const localeTexts = {
    radio: {
        import: {
            configErrors: {
                RADIO_CONFIG_TIMEOUT: "Timeout.",
                RADIO_CONFIG_WRITE: "Write failed.",
                RADIO_CONFIG_CONFLICT: "Changed on server.",
            },
            loading: "Loading", saving: "Saving", loaded: "Loaded", applied: "Saved",
        },
    },
}
const source = ["utils", "radio"].map(name => fs.readFileSync("src/dashboard/assets/js/" + name + ".js", "utf8")).join("\n")
const api = vm.runInNewContext(source + "\n({ radioCover, matchRadioStations, parseRadioImport, mergeRadioImport, radioImportJson, RadioImport })",
    { URL, TextEncoder, setTimeout, clearTimeout, localeTexts })
const stream = "https://audio.example.org/live"
const jazz = { name: "Jazz", url: stream }
const pop = { name: "Pop", url: "https://radio.example.org/high-mp3", country: "PL", genre: "Pop" }

test("the US catalogue keeps station call signs legible and matches the guide", () => {
    const catalogue = JSON.parse(fs.readFileSync("src/bot/voicelink/stations.json", "utf8"))
    assert.equal(new Set(catalogue.map(row => row.id)).size, catalogue.length)
    const us = catalogue.filter(row => row.country === "US")
    assert.equal(us.length, 15)
    for (const row of us.filter(row => /^[WK][A-Z]{2,3} /.test(row.name))) {
        assert.equal(api.radioCover(row.name).letters, row.name.split(" ")[0])
    }
    const guide = fs.readFileSync("docs/radio.md", "utf8")
    const examples = ["m3u", "json"].map(ext => {
        const text = guide.split("```" + ext + "\n")[1].split("```")[0]
        return api.mergeRadioImport([], api.parseRadioImport(text, ext)).stations
    })
    assert.equal(examples[0].length, 2)
    assert.deepEqual(examples[0], examples[1])
})

test("radio filters keep unknown countries out of regions and put USA on a separate filter", () => {
    const stations = [
        { name: "Radio Łódź", country: "PL", genre: "Pop" },
        { name: "Groove", country: "US", custom: true },
        { name: "Monde", country: "FR", genre: "Jazz" },
        { name: "Local", country: "", custom: true },
    ]
    const names = new Intl.DisplayNames(["pl"], { type: "region" })
    const find = (filter, query) => Array.from(api.matchRadioStations(stations, filter, query, names), station => station.name)
    assert.deepEqual(find("all"), ["Radio Łódź", "Groove", "Monde", "Local"])
    assert.deepEqual(find("PL", "LODZ pop"), ["Radio Łódź"])
    assert.deepEqual(find("US"), ["Groove"])
    assert.deepEqual(find("international"), ["Monde"])
    assert.deepEqual(find("all", "francja jazz"), ["Monde"])
    assert.deepEqual(find("custom"), ["Groove", "Local"])
})

test("radio import reads JSON and extended M3U, keeping the first entry for a duplicate URL", () => {
    const json = '\uFEFF' + JSON.stringify([jazz])
    const m3u = [
        '#EXTM3U',
        '#EXTINF:-1 tvg-name="News, Talk",Repeated Jazz',
        'https://Audio.example.org:443/live',
        '#EXTINF:-1 tvg-country="pl" group-title="Pop",Pop',
        'https://radio.example.org/high-mp3',
    ].join("\r\n")
    const fromJson = api.mergeRadioImport([], api.parseRadioImport(json, "json"))
    const combined = api.mergeRadioImport(fromJson.stations, api.parseRadioImport(m3u, "m3u"))
    assert.equal(combined.added, 1)
    assert.equal(combined.duplicates, 1)
    assert.deepEqual(JSON.parse(api.radioImportJson(combined.stations)), [{ ...jazz, country: "", genre: "" }, pop])
})

test("radio import rejects unsafe URL shapes, invalid text, unsupported playlists and oversized input", () => {
    const invalidUrls = [
        "http://audio.example.org/live", "https://127.0.0.1/live", "https://[::1]/live", "https://box.local/stream",
        "https://user@audio.example.org/live", "https://audio.example.org:2443/live", stream + "?access_token=a",
        stream + "#key", "https://audio.example.org/sub/../live", "https://audio.example.org/live//mp3",
        "https://audio.example.org/auth/opaque/live", "https://audio.example.org/stream%2Flive",
        "https://audio.example.org/live.m3u8", "https://audio.example.org/live-aacp", "https://audio.example.org/playlist",
    ]
    for (const url of invalidUrls) {
        assert.throws(() => api.mergeRadioImport([], [{ ...jazz, url }]), { message: "URL", row: 1 }, url)
    }
    for (const name of ["<script>", "Jazz\u202e", "\u00A0Jazz", "😀".repeat(81)]) {
        assert.throws(() => api.mergeRadioImport([], [{ ...jazz, name }]), { message: "NAME", row: 1 })
    }
    assert.throws(() => api.mergeRadioImport([], [{ ...jazz, country: "zz" }]), { message: "COUNTRY" })
    assert.throws(() => api.mergeRadioImport([], [{ ...jazz, country: "ß" }]), { message: "COUNTRY" })
    assert.throws(() => api.mergeRadioImport([], [{ ...jazz, logo: "https://example.org/a.png" }]), { message: "JSON" })
    assert.throws(() => api.parseRadioImport(stream, "m3u"), { message: "M3U" })
    assert.throws(() => api.parseRadioImport("#EXTM3U\n#EXT-X-VERSION:3\n" + stream, "m3u"), { message: "M3U" })
    assert.throws(() => api.parseRadioImport("😀".repeat(16_385), "json"), { message: "SIZE" })
    const tooMany = Array.from({ length: 101 }, (_, index) => ({ ...jazz, url: stream + index }))
    assert.throws(() => api.mergeRadioImport([], tooMany), { message: "COUNT" })
    assert.equal(JSON.parse(api.radioImportJson(api.mergeRadioImport([], [{ ...jazz, name: "😀".repeat(80) }]).stations))[0].name, "😀".repeat(80))
})

test("radio settings correlate requests and preserve a draft on conflict or disconnect", () => {
    const sent = []
    const editor = Object.assign(Object.create(api.RadioImport.prototype), {
        player: { selectedBot: { id: "1" }, send(data) { sent.push(data) } },
        panel: { open: true }, status: {}, stations: [], saved: "[]\n", sequence: 0,
        updateControls() {}, render() {},
    })
    editor.connectionChanged()
    assert.equal(sent[0].op, "getRadioConfig")
    editor.receive({ requestId: 99, revision: "wrong", stations: [pop], editable: true })
    assert.equal(editor.stations.length, 0)
    editor.receive({ requestId: sent[0].requestId, revision: "baseline", stations: [jazz], editable: true })
    assert.equal(editor.dirty, false)
    editor.stations.push(pop)
    editor.requestConfig("setRadioConfig")
    assert.equal(sent[1].revision, "baseline")
    assert.equal(sent[1].stations.length, 2)
    editor.receive({ requestId: sent[1].requestId, error: { code: "RADIO_CONFIG_CONFLICT", reference: "a".repeat(32) } })
    assert.equal(editor.stations.length, 2)
    assert.equal(editor.revision, null)
    assert.match(editor.status.textContent, /RADIO_CONFIG_CONFLICT · a{32}/)
    editor.requestConfig("setRadioConfig")
    assert.equal(sent.length, 2, "stale drafts cannot overwrite a newer revision")
    editor.player.selectedBot = null
    editor.connectionChanged()
    editor.player.selectedBot = { id: "1" }
    editor.connectionChanged()
    assert.equal(sent.length, 2, "reconnect keeps edited stations until an explicit reload")
    editor.requestConfig("getRadioConfig")
    editor.receive({ requestId: sent[2].requestId, revision: "fresh", stations: [pop], editable: true })
    assert.equal(editor.stations.length, 1)
    assert.equal(editor.dirty, false)
    editor.stations = []
    editor.requestConfig("setRadioConfig")
    assert.equal(sent[3].stations.length, 0, "saving an empty list removes all custom stations")
    editor.receive({ requestId: sent[3].requestId, revision: "empty", stations: [], editable: true })
    assert.equal(editor.dirty, false)
    assert.equal(editor.status.textContent, "Saved")

    editor.requestConfig("getRadioConfig")
    editor.receive({ requestId: sent[4].requestId, revision: null, stations: [], editable: false, override: true })
    assert.equal(editor.status.textContent, "Loaded")
    assert.equal(editor.override, true)
    editor.stations.push(pop)
    editor.requestConfig("setRadioConfig")
    assert.equal(sent.length, 5, "a read-only catalogue still allows preparing a local draft")
})
