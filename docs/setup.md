# Install Vocard

[Overview](../README.md) · [Polski](../README.pl.md) · [Update or roll back](#update-or-roll-back)

One installation serves **one Discord server**. Use a Linux x86-64 Docker host with AVX for MongoDB, a private data directory, an HTTPS domain and a reverse proxy that supports WebSockets. The examples below use TrueNAS Apps with Docker Compose.

| Choose a template | When to use it |
| --- | --- |
| [Separate dashboard and audio](../deploy/docker/compose.truenas.split.yaml) | Restart the web service independently. One shared image, two containers and one host mount each. |
| [Single container](../deploy/docker/compose.truenas.latest.yaml) | Run all processes together. Restarting the container interrupts playback. |

**Radio** works without extra keys. After setup, [add your stations or import an M3U or JSON list](radio.md). Leave `VOCARD_RADIO_URLS` empty to enable the editor.

## 1. Connect your Discord server

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications). Keep the **Application ID**, OAuth2 **Client Secret** and bot **Token** private.
2. Under **Bot**, enable **Server Members Intent** and **Message Content Intent**. Under **OAuth2**, add the exact redirect URL, for example `https://music.example.org/callback`.
3. Install the app on your server with both `bot` and `applications.commands` scopes. Grant View Channels, Send Messages, Embed Links and Read Message History as needed. On the voice channel, grant View Channel, Connect and Speak.
4. Enable Developer Mode in Discord, then right-click your server and copy its ID.

## 2. Prepare storage before starting Compose

For a fresh split installation, create the private data directory and an empty `web` subdirectory on the host. Set both to owner `568:568` and mode `0700`. Creating them first prevents Docker from creating the paths with a different owner. Keep the template service names, roles and user IDs.

In TrueNAS Apps, paste your chosen template as a custom YAML app. Replace `/mnt/POOL/vocard` everywhere with the exact path to your directory, including capitalization. Replace `192.168.1.50` with your host's LAN address.

- **Audio** mounts the entire directory at `/config`. It owns the database and writes the dashboard exchange file and reports.
- **Web** mounts only the `web` subdirectory at `/config:ro`. Keep this mount read-only. Never put a bot token or private environment file in this subdirectory.
- **Single container** mounts only the main data directory. It needs no separate web mount.

For an existing installation, [back up first](#update-or-roll-back). Keep the database and its matching hidden `.runtime-secrets.json` together. Never run two audio services on the same data directory.

## 3. Fill in the template

Use the same image for both services. Quote IDs as strings. Never share the completed YAML or commit it to Git.

| Setting | Split service | Value |
| --- | --- | --- |
| `VOCARD_CLIENT_ID` | Both | Discord Application ID |
| `VOCARD_DOMAIN` | Both | Hostname only, e.g. `music.example.org` |
| `VOCARD_GUILD_ID` | Both | Discord server ID |
| `VOCARD_CLIENT_SECRET` | Web | Discord OAuth2 client secret |
| `VOCARD_TOKEN` | Audio | Discord bot token |
| `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` | Audio | Optional Spotify app credentials. Leave both empty to skip Spotify. |

With the single-container template, supply all values in that service or use a private [vocard.env](../deploy/docker/vocard.env.example) in the main data directory. Nonempty values in the template take precedence.

## 4. Sign in and test playback

Route `https://music.example.org` to `http://192.168.1.50:47825` using your own addresses. Forward the entire path and query string, preserve `Host` and `Origin`, and allow WebSocket upgrades on `/ws_user`. Restrict the HTTP port to the proxy. The internal bot connection on port 8002 stays inside the Compose network.

Start the app. In the split layout, check that **both** services are running. Sign in with Discord, join a voice channel and select a track in the dashboard or use `/play` in Discord. A second member on your channel should see the same queue.

| Symptom | First check |
| --- | --- |
| Web waits for keys | Check the audio logs first, then the host paths and [runtime permissions](runtime-permissions.md). Audio creates `web.json`. |
| Sign-in loops or the page stays disconnected | Compare the HTTPS domain with the OAuth callback and verify WebSocket forwarding. |
| The proxy returns 502 | Check `/health` from the proxy network. This tests the dashboard only. |
| The bot accepts commands but stays silent | Check the bot's membership and permissions on the specific voice channel. |
| You hear a dropout | Note local time and the source. Save the [audio report](../README.md#investigate-a-dropout) before replacing containers. |

## Update or roll back

1. Save the current YAML privately, note the running image digest and export any needed diagnostics. The `latest` tag can change.
2. Stop the app and snapshot the complete data directory, including hidden files. When migrating from the single container, prepare the `web` subdirectory first. Keep the existing root path and callback.
3. Pull `ghcr.io/olywas/vocard:latest` and recreate the services together. Restarting an existing container alone reuses its previous image.
4. Check the version under profile settings. Verify login, saved playlists, playback and diagnostics.
5. To roll back, stop the services and restore the previous template and pinned image. If a data restore is needed, preserve the current copy and restore the database and keys from the same snapshot.

See [release notes](../CHANGELOG.md) for version-specific changes and the [development guide in Polish](development.md) for local builds and tests.
