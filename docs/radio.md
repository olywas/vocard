# Radio stations

Open **Radio** and pick a station to add it to the shared queue. If something is already playing, the station waits its turn. A live station has no scheduled end. Use **Skip** to move on. When a supported broadcaster provides song information, the player shows the track and artist.

## Add a station to your server

The Discord server owner or an **Administrator** can open **Radio → Import stations** or **Server → your server → Manage radio stations**. Listeners can play the saved stations without those permissions.

1. Enter a station name and a direct, public HTTPS address for an MP3 stream. A broadcaster's home page will not work.
2. Optionally add a two-letter country code such as `US`, `GB` or `PL` and a genre. Click **Add station** to put it in the draft.
3. Review the list and click **Save radio stations**. Open **Radio → Custom** to see it. No restart is required.

To remove a custom entry, choose **Remove station** in the editor and save. Use **Download radio.json** to keep a copy of the draft. If another administrator has changed the list, export your draft before reloading the saved version.

## Import several stations at once

Use **Load radio.json or an M3U playlist**, or paste an extended M3U list and click **Add pasted stations**. Each address needs a preceding `#EXTINF` line. For example, these two [SomaFM channels](https://somafm.com/listen/) are outside the built-in selection.

```m3u
#EXTM3U
#EXTINF:-1 tvg-country="US" group-title="Ambient",Deep Space One
https://ice5.somafm.com/deepspaceone-128-mp3
#EXTINF:-1 tvg-country="US" group-title="Electronic",DEF CON Radio
https://ice5.somafm.com/defcon-128-mp3
```

The equivalent JSON file contains an array of stations.

```json
[
  {"name":"Deep Space One","country":"US","genre":"Ambient","url":"https://ice5.somafm.com/deepspaceone-128-mp3"},
  {"name":"DEF CON Radio","country":"US","genre":"Electronic","url":"https://ice5.somafm.com/defcon-128-mp3"}
]
```

Import merges entries into your draft and skips duplicate URLs. **Save radio stations** publishes the result to connected dashboards. The custom list can hold up to 100 stations and 64 KiB of UTF-8 JSON. Use at most 80 characters for a name, 60 for a genre and 512 for a URL.

## If a station won't play

- **Saved but silent** — Saving checks the format. The bot contacts the station only at playback. Use a public DNS name over HTTPS on port 443 and a direct MP3 response. A mount such as `/live` can work without a file extension. Redirects, signed links, query strings, credentials, private addresses and HLS playlists are unsupported for imports. Station availability can vary by region.
- **Save unavailable** — An explicit `VOCARD_RADIO_URLS` takes precedence over the built-in list and disables dashboard writes. Keep it if the deployment restricts stations. Leave it empty to use the standard catalogue and editor.
- **File or permission error** — The audio process needs write access to its existing `/config` mount. It writes `/config/radio.json` when you save. The web service keeps its read-only mount. Both services must run the same release. See [storage permissions](runtime-permissions.md).
- **Using an external Lavalink node** — Dashboard imports use the bundled local Lavalink and a loopback relay. No new public port is needed. Never put secrets in stream URLs. Other listeners can see station details.

## What's in the catalogue

[Browse the 38 built-in stations](../src/bot/voicelink/stations.json). **Poland** has 16 stations. **USA** has 15 US stations and channels with English-language programming and music. **International** covers the other seven in Belgium, France and Germany. **Custom** includes your additions, even when they have no country code. Search by station, country or genre.

| Region | Broadcaster directories |
| --- | --- |
| New York | [WNYC, WQXR, New Sounds, Operavore and New Standards](https://prod.wnyc.org/audio-other-formats/) |
| Austin and Seattle | [KUT, KUTX and AMX](https://www.kut.org/how-to-listen) · [KUOW](https://m.kuow.org/stream) |
| San Francisco | [Groove Salad](https://somafm.com/groovesalad/directstreamlinks.html) · [Indie Pop Rocks!](https://somafm.com/indiepop/directstreamlinks.html) · [Lush](https://somafm.com/lush/directstreamlinks.html) · [Drone Zone](https://somafm.com/dronezone/directstreamlinks.html) · [Beat Blender](https://somafm.com/beatblender/directstreamlinks.html) · [Secret Agent](https://somafm.com/secretagent/directstreamlinks.html) |
| Europe | [Deutschlandradio](https://www.deutschlandradio.de/streamingdienste-100.html) · [RTBF](https://support.rtbf.be/hc/fr-fr/articles/16393535008401-Liens-URL-des-cha%C3%AEnes-radio-et-webradios) · [Radio France](https://developers.radiofrance.fr/doc/tutorial-by-example/list-brands) |

[Back to Vocard](../README.md)
