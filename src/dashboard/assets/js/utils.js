const HTML_ENTITIES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const IPC_RATE_LIMIT_CODE = "IPC_REQUEST_RATE_LIMITED";

function errorReference(code, reference) {
    return typeof reference === "string" && /^[a-f0-9]{32}$/.test(reference)
        ? `${code} · ${reference}` : code;
}

function ipcRateLimitMessage(reference) {
    return `${localeTexts.ipcRateLimited} (${errorReference(IPC_RATE_LIMIT_CODE, reference)})`;
}

// Preferences must not prevent startup in privacy mode.
const preferences = {
    getItem(key) {
        try { return localStorage.getItem(key); } catch { return null; }
    },
    setItem(key, value) {
        try { localStorage.setItem(key, value); } catch { /* Optional preference. */ }
    },
};

function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, character => HTML_ENTITIES[character]);
}

function webUrl(value) {
    if (typeof value !== "string") return "";
    try {
        const url = new URL(value);
        if ((url.protocol === "https:" || url.protocol === "http:") && !url.username && !url.password) {
            return url.href;
        }
    } catch {
        return "";
    }
    return "";
}

function imageUrl(value, fallback = "") {
    if (typeof value === "string" && /^\/static\/img\/[\w-]+\.(?:png|svg|ico)$/i.test(value)) {
        return value;
    }
    return webUrl(value) || fallback;
}

function originalTrackLink(track) {
    const id = track?.identifier;
    if (typeof id !== "string") return null;
    const source = String(track.source ?? "").toLowerCase().replace(/[-_ ]/g, "");
    if (source === "spotify" && id.length === 22 && !/[^A-Za-z0-9]/.test(id)) {
        return { href: `https://open.spotify.com/track/${id}`, label: localeTexts.trackActions.spotify, source };
    }
    if (["youtube", "youtubemusic", "ytmusic"].includes(source) && id.length === 11 && !/[^A-Za-z0-9_-]/.test(id)) {
        return { href: `https://www.youtube.com/watch?v=${id}`, label: localeTexts.trackActions.youtube, source };
    }
    return null;
}

function httpsTrackUrl(value) {
    if (typeof value !== "string" || !/^https:\/\//i.test(value) || /[\s\\\x00-\x1f\x7f]/.test(value)) return null;
    try {
        const url = new URL(value);
        return url.port || url.username || url.password ? null : url;
    } catch {
        return null;
    }
}

function copyableTrackUrl(track) {
    const original = originalTrackLink(track);
    if (original) return original.href;
    const url = httpsTrackUrl(track?.uri);
    if (!url) return "";

    const { hostname, pathname } = url;
    switch (track.source) {
        case "soundcloud": {
            if (!["soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"].includes(hostname)) return "";
            const permalink = /^\/([a-z0-9_-]+)\/([a-z0-9_.-]+)\/?$/i.exec(pathname);
            if (!permalink || /^(discover|search|stream|redirect|you|pages|settings)$/i.test(permalink[1]) ||
                /^(tracks|sets|likes|reposts|albums|popular-tracks|spotlight)$/i.test(permalink[2])) return "";
            return `https://soundcloud.com/${permalink[1]}/${permalink[2]}`;
        }
        case "bandcamp": {
            if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.bandcamp\.com$/.test(hostname) ||
                /^(www|api|daily|discover|help|s4|secure|support)\./.test(hostname)) return "";
            const song = /^\/track\/([a-z0-9_-]+)\/?$/i.exec(pathname)?.[1];
            return song ? `https://${hostname}/track/${song}` : "";
        }
        case "twitch": {
            if (!["twitch.tv", "www.twitch.tv", "m.twitch.tv"].includes(hostname)) return "";
            const channel = /^\/([a-z0-9_]{3,25})\/?$/i.exec(pathname)?.[1]?.toLowerCase();
            if (!channel || /^(activate|collections|directory|downloads|embed|inventory|login|p|popout|products|redirect|search|settings|signup|store|subscriptions|turbo|videos|wallet)$/.test(channel)) return "";
            return `https://www.twitch.tv/${channel}`;
        }
        case "vimeo": {
            if (url.searchParams.has("h")) return "";
            const id = hostname === "player.vimeo.com"
                ? /^\/video\/([0-9]+)\/?$/.exec(pathname)?.[1]
                : ["vimeo.com", "www.vimeo.com"].includes(hostname) && /^\/([0-9]+)\/?$/.exec(pathname)?.[1];
            return id ? `https://vimeo.com/${id}` : "";
        }
        case "nico":
        case "niconico": {
            const id = hostname === "nico.ms"
                ? /^\/((?:sm|nm|so)[0-9]+)\/?$/.exec(pathname)?.[1]
                : ["nicovideo.jp", "www.nicovideo.jp"].includes(hostname) && /^\/watch\/((?:sm|nm|so)[0-9]+)\/?$/.exec(pathname)?.[1];
            return id ? `https://www.nicovideo.jp/watch/${id}` : "";
        }
        default:
            return "";
    }
}

function directMp3Url(track) {
    if (track?.isStream || (track?.source !== "mp3" && (track?.source !== "http" || track.isStream !== false))) return "";
    const url = httpsTrackUrl(track.uri);
    if (!url || /[?#]/.test(track.uri) || !/\.mp3$/i.test(url.pathname)) return "";

    const { hostname } = url;
    const domain = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})$/i;
    const localSuffix = /\.(?:arpa|corp|example|home|internal|intranet|invalid|lan|local|localdomain|localhost|onion|private|test)$/i;
    return domain.test(hostname) && !localSuffix.test(hostname) ? url.href : "";
}

const DIRECT_TRACK_PROVIDERS = new Map([
    ["bandcamp", "Bandcamp"],
    ["vimeo", "Vimeo"],
    ["nico", "Niconico"],
    ["niconico", "Niconico"],
]);

function controllerTrackLinkHtml(track) {
    const original = originalTrackLink(track);
    if (original?.source === "spotify") {
        return trackLinkHtml({ ...original, name: "Spotify", icon: "fa-brands fa-spotify" });
    }
    if (original) {
        const uri = httpsTrackUrl(track.uri);
        const music = original.source !== "youtube" || (
            uri?.hostname === "music.youtube.com" && uri.pathname === "/watch" && uri.searchParams.get("v") === track.identifier
        );
        return trackLinkHtml({
            href: music ? `https://music.youtube.com/watch?v=${track.identifier}` : original.href,
            label: music ? localeTexts.trackActions.youtubeMusic : original.label,
            name: music ? "YouTube Music" : "YouTube",
            icon: "fa-brands fa-youtube",
        });
    }
    if (track?.source === "soundcloud") {
        const href = copyableTrackUrl(track);
        if (!href || [...new URL(track.uri).searchParams.keys()].some(key => !/^(?:utm_[a-z_]+|in|ref|referrer|si)$/i.test(key))) return "";
        return trackLinkHtml({ href, label: localeTexts.trackActions.soundcloud, name: "SoundCloud", icon: "fa-brands fa-soundcloud" });
    }
    const provider = DIRECT_TRACK_PROVIDERS.get(track?.source);
    if (provider && !track.isStream) {
        const href = copyableTrackUrl(track);
        if (!href || [...new URL(track.uri).searchParams.keys()].some(key => !/^(?:utm_[a-z_]+|from|share|ref|referrer|autoplay)$/i.test(key))) return "";
        return trackLinkHtml({ href, label: formatString(localeTexts.trackActions.provider, provider), name: provider });
    }
    const href = directMp3Url(track);
    return href ? trackLinkHtml({ href, label: localeTexts.trackActions.mp3, name: "MP3", icon: "fa-solid fa-music" }) : "";
}

function radioSongLink(song) {
    const url = new URL("https://www.youtube.com/results");
    url.searchParams.set("search_query", `${song.artist} ${song.title}`);
    return { href: url.href, label: localeTexts.trackActions.radioSearch };
}

function trackLinkHtml(link, text = "") {
    if (!link) return "";
    const label = escapeHtml(link.label);
    if (text) {
        return `<a class="track-source-link track-title-link" href="${escapeHtml(link.href)}" target="_blank" rel="noopener noreferrer" title="${label}" aria-label="${escapeHtml(text)} · ${label}">${escapeHtml(text)}</a>`;
    }
    const icon = link.icon
        ? `<i class="${escapeHtml(link.icon)}" aria-hidden="true"></i>`
        : '<i class="material-symbols-outlined" aria-hidden="true">open_in_new</i>';
    const name = link.name ? `<span class="track-source-name">${escapeHtml(link.name)}</span>` : "";
    return `<a class="track-source-link track-action" href="${escapeHtml(link.href)}" target="_blank" rel="noopener noreferrer" title="${label}" aria-label="${label}">${icon}${name}</a>`;
}

function trackSongText(track, radioSong) {
    const httpStream = track?.source === "http" && track.isStream;
    const artist = radioSong?.artist ?? (httpStream ? "" : track?.author);
    const title = radioSong?.title ?? track?.title;
    return artist?.trim() && title?.trim() ? `${artist.trim()} – ${title.trim()}` : "";
}

function trackActionsHtml(track, radioSong, { includeLink = true } = {}) {
    const name = trackSongText(track, radioSong);
    const link = includeLink ? trackLinkHtml(originalTrackLink(track)) : "";
    const label = name ? escapeHtml(localeTexts.trackActions.copySong) : "";
    const copy = name ? `<button type="button" class="track-copy-song track-action" data-copy-song="${escapeHtml(name)}" title="${label}" aria-label="${label}">
        <i class="material-symbols-outlined" aria-hidden="true">content_copy</i>
    </button>` : "";
    return link || copy ? `<div class="track-actions">${link}${copy}</div>` : "";
}

async function copyTrackText(player, value, success) {
    const clipboard = globalThis.navigator?.clipboard;
    let code = !value ? "DASHBOARD_CLIPBOARD_EMPTY" : !clipboard?.writeText ? "DASHBOARD_CLIPBOARD_UNAVAILABLE" : "";
    if (!code) {
        try {
            await clipboard.writeText(value);
        } catch {
            code = "DASHBOARD_CLIPBOARD_WRITE_FAILED";
        }
    }
    if (!code) {
        player.tm.showToast("success", success);
        return;
    }
    const reference = globalThis.crypto?.randomUUID?.() ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    console.warn(code, {
        reference, time: new Date().toISOString(), version: document.body?.dataset?.version,
        component: "dashboard", operation: "clipboard.writeText",
    });
    player.tm.showToast("error", `${localeTexts.trackActions.copyFailed} (${code} · ${reference})`);
}

function msToReadableTime(ms) {
    let totalSeconds = Math.floor(ms / 1000);

    let hours = Math.floor(totalSeconds / 3600);
    let minutes = Math.floor((totalSeconds % 3600) / 60);
    let seconds = totalSeconds % 60;

    minutes = (minutes < 10) ? "0" + minutes : minutes;
    seconds = (seconds < 10) ? "0" + seconds : seconds;

    let timeString = "";
    if (hours > 0) {
        timeString += hours + ":" + minutes + ":" + seconds;
    } else {
        timeString += minutes + ":" + seconds;
    }

    return timeString;
}

function shuffleArray(array) {
    for (let i = array.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [array[i], array[j]] = [array[j], array[i]];
    }
}

function darkenColor(rgb, percent) {
    return rgb.map(color => Math.max(0, Math.min(255, Math.floor(color * (1 - percent)))));
}

function isDarkColor(rgb) {
    const brightness = (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]);
    return brightness < 128;
}

function capitalize(string) {
    if (!string) return '';
    return string.charAt(0).toUpperCase() + string.slice(1);
}

function formatString(str, ...args) {
    return str.replace(/{(\d+)}/g, (match, number) => typeof args[number] !== 'undefined' ? args[number] : match);
};
