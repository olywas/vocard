# Vocard · Discord music bot & DJ dashboard

**Build a queue together, mix the next track in your browser and listen in Discord.** This self-hosted fork brings [Vocard](https://github.com/ChocoMeow/Vocard) and [Vocard-Dashboard](https://github.com/ChocoMeow/Vocard-Dashboard) together in one Docker image for one Discord server.

**[Get started](docs/setup.md)** · [DJ console](#mix-a-set) · [Audio engine](#inside-the-audio-engine) · [Release notes](CHANGELOG.md) · [Po polsku](README.pl.md)

[![Vocard DJ console with a turntable, effects, crossfade controls and the shared Discord queue](docs/showcase/dj-console.jpg)](docs/showcase/dj-console.jpg)

*English dashboard preview with sample tracks and simulated playback. Open any screenshot at full size.*

## What this fork adds

- **For listeners** — drag in Spotify links, pick tracks from a playlist, save favourites and see what just played on the radio.
- **For DJs** — scratch the record, jump to cue points, shape the EQ and blend tracks with a live view of the overlap.
- **For server owners** — run the dashboard separately from the bot, inspect the audio buffer and download a timeline of playback events.

## Mix a set

Queue two seekable tracks and open **DJ Console** with DJ permissions. Set an overlap of **1–12 seconds**. Use **Transition now** to start the mix yourself or let **Auto transition** handle the end of the track. The server remembers the switch and duration.

[![Four-second crossfade showing the playhead moving across the outgoing and incoming power curves](docs/showcase/crossfade.gif)](docs/showcase/crossfade.gif)

*The white line follows the mix. In this four-second example, both tracks contribute equally at the midpoint. The next track continues from where the mix leaves it.*

The preview works with an empty queue. For a live mix, turn off single-track repeat and choose a second track long enough for the overlap at the selected tempo. If the queue ends, the last track plays out.

- **Turntable** — drag the rim to scratch or the label to seek. Store three positions on the current track with cues A, B and C.
- **Tempo and pitch** — drag either value horizontally. Each has its own glide time from 0 to 5 seconds.
- **Effects** — choose from nine effects including 8D, Nightcore and Vaporwave. Adjust fade-in and fade-out separately. **OFF** keeps your EQ, tempo and pitch.
- **Layout** — resize and move controls. Your browser remembers the layout for your account.

### Shape the sound

Use three knobs for quick adjustments or switch to **15 bands**. The response curve shows how the filter changes gain across frequencies. Watch the peaks when boosting several bands together.

[![Voice preset with a calculated EQ response in decibels and 15 gain sliders from 25 Hz to 16 kHz](docs/showcase/equalizer.jpg)](docs/showcase/equalizer.jpg)

## Build a shared queue

Paste a Spotify playlist link, queue everything or select just the tracks you want. Save a linked playlist to keep it in the sidebar. The dashboard distinguishes the Spotify owner from the Discord member who imported it.

[![Night Drive playlist with two tracks selected and the Add selected to queue button showing the count](docs/showcase/playlist.jpg)](docs/showcase/playlist.jpg)

Saved imports refresh about once a day. Choose **⋯ → Synchronize now** to update sooner. Sync follows the source order and removals while leaving the playing queue alone.

| Source | What you can do |
| --- | --- |
| YouTube & YouTube Music | Search by title or artist, or paste a link. Basic setup needs no YouTube Data API key. |
| Spotify | With optional credentials, search or import playlists. Spotify supplies metadata. Vocard looks for a recording on YouTube, so matches can differ. |
| SoundCloud | Search or paste public track and playlist links. Audio comes from SoundCloud. |
| Internet radio | Tune in to 16 Polish stations and FIP by default. See the artist, title and recent songs when the station provides them. Live streams have no scratch or crossfade. |

**Home** shows recent plays and recommendations. Use **Explore** to find music, then add tracks to the same queue your friends see. Server managers can configure the DJ role, voting, duplicates, queue mode and 24/7 mode.

## Inside the audio engine

The [Quart dashboard](src/dashboard/) sends commands over WebSocket. The [Python bot](src/bot/) manages the queue. Lavalink sends the audio to Discord voice, so the browser can close while the music keeps playing.

| Stage | What happens |
| --- | --- |
| [Prepare](docker/prefetch/) | For eligible tracks, Vocard prepares up to about eight seconds of the next song in memory. It falls back to a normal start if the queue changes. |
| [Process](docker/opus/) | Lavalink 4.3.0 and LavaPlayer 2.2.7 handle playback. The fork integrates libopus 1.6.1 through JNI and can pass compatible Opus frames through when processing allows. |
| [Send](docker/udp/) | A native C scheduler spaces outgoing voice packets at a target interval of 20 ms. |
| [Measure](docker/telemetry/) | Inspect frame timing, source reads, buffer depth, Opus encoding and gaps in outgoing traffic. |

### Investigate a dropout

Open **Settings → Audio diagnostics** with server management permissions. Compare voice ping with gateway ping, then check whether the buffer fell or the sender went quiet at the same time.

[![Example diagnostics showing Discord latency, UDP and frame gaps, buffer depth, errors, transfer rates and Opus frames](docs/showcase/audio-diagnostics.jpg)](docs/showcase/audio-diagnostics.jpg)

*Illustrative data from the dashboard demo. These charts describe the sender. They cannot establish packet loss at a listener.*

Choose the last **1, 5, 15 or 60 minutes**. **Download report** exports JSONL with UTC timestamps for comparison with server logs. The charts use local time.

## Run Vocard

The [TrueNAS split template](deploy/docker/compose.truenas.split.yaml) runs the same image twice. **Web** serves the dashboard, nginx and Discord OAuth. **Audio** runs the Python bot, discord.py, MongoDB and Lavalink. Only the web service publishes a port. A [single-container template](deploy/docker/compose.truenas.latest.yaml) is also available.

1. Prepare an x86-64 host with AVX, Docker, an HTTPS domain and a reverse proxy with WebSocket support.
2. [Set up the Discord app and storage](docs/setup.md) before starting the containers.
3. Sign in, join a voice channel and add a track. The dashboard starts in Polish. Switch to English under **Ustawienia** in the profile menu.

**[Installation and upgrades](docs/setup.md)** · [Storage permissions](docs/runtime-permissions.md) · [Build and test](docs/development.md) · [Polish guide](README.pl.md)

## Changes and credits

[Version 1.4.3](CHANGELOG.md) keeps completed effect fades from restarting after a seek, remembers automatic transitions and separates deferred frame reads from inserted silence in diagnostics. [Browse all releases](https://github.com/olywas/vocard/releases).

This is an independent fork of two projects by ChocoMeow. The [bot](src/bot/) is licensed under [MIT](src/bot/LICENSE). The [dashboard](src/dashboard/) is licensed under [AGPLv3](src/dashboard/LICENSE), as are the [fork's runtime files, tests and documentation](LICENSE). See [NOTICE](NOTICE.md) for upstream revisions and third-party credits. Each deployed dashboard provides its corresponding source at `/source.zip`.
