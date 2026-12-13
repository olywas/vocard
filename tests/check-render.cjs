const assert = require("node:assert/strict")
const fs = require("node:fs")
const vm = require("node:vm")

const source = ["utils", "search", "action", "objects", "transformer"].map(name =>
    fs.readFileSync(`src/dashboard/assets/js/${name}.js`, "utf8")
).join("\n")
const appended = []
const localeTexts = { effects: { tags: {} }, resultsFoundCount: "Results" }
const view = {
    append: html => appended.push(html),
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
    ({ buildTrackRowHtml, buildTrackCardHtml, buildPlaylistCardHtml, buildLyricHtml,
        searchTrackRow, members: Player.prototype.updateChannelMemberView, Track, CurrentArtistPortrait,
        getTracks: methods.getTracks, initPlayerState: Player.prototype.init, decode })`, context)

for (const html of [api.buildTrackRowHtml(1, track), api.buildTrackCardHtml(track)]) {
    assert.match(html, /R&amp;B &lt;Live&gt; &quot;Remix&quot;/)
    assert.match(html, /O&#39;Connor &amp; Sons/)
    assert.match(html, /src="https:\/\/media\.example\.test\/cover\.png\?w=18&amp;h=32"/)
}
const playlist = api.buildPlaylistCardHtml({ id: 4, title: "A < B", imageUrl: "ftp://media.example.test/cover.png" })
assert.match(playlist, /A &lt; B/)
assert.match(playlist, /src="\/static\/img\/notFound\.png"/)

const spotifyTrack = new api.Track({ ...track, artworkUrl: undefined, sourceName: "spotify" })
const searchRow = api.searchTrackRow(spotifyTrack)
assert.match(searchRow, /R&amp;B &lt;Live&gt;/)
assert.match(searchRow, /data-source="spotify">Spotify/)
assert.match(searchRow, /src="\/static\/img\/notFound\.png"/)
api.members.call({ users: { 1: { userId: "1", name: 'A "B" & Co', avatarUrl: "/static/img/notFound.png" } } })
assert.match(appended.pop(), /src="\/static\/img\/notFound\.png" alt="A &quot;B&quot; &amp; Co"/)

const lyrics = api.buildLyricHtml("test-lyrics", { title: "A < B", lyrics: { default: ["A & B\nC < D"] } })
assert.match(lyrics, /A &lt; B/)
assert.match(lyrics, /A &amp; B<br>C &lt; D/)

const refreshedPlayer = {
    searchList: ["visible-search-result"], updateCurrentQueuePos() {}, updateSelectedBotView() {},
    updateChannelMemberView() {}, updateFilterView() {}, updateInfo() {},
}
api.initPlayerState.call(refreshedPlayer)
assert.deepEqual(refreshedPlayer.searchList, ["visible-search-result"])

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
