// Profile, recommendations and the public chart have independent lifetimes.
// A late reply must not replace the results of a retry or a new connection.
class MusicRequests {
    constructor() {
        this.sequence = 0;
        this.active = new Map();
    }

    begin(key, onTimeout, automatic = false, retry = null) {
        if (this.active.has(key)) return null;
        const id = automatic ? undefined : ++this.sequence;
        const timer = setTimeout(() => {
            if (this.finish(key, id)) onTimeout();
        }, 10_000);
        this.active.set(key, { id, timer, retry });
        return id;
    }

    receive(key, { requestId, error }) {
        const pending = this.active.get(key);
        if (!this.finish(key, requestId)) return false;
        const wait = error?.retryAfterMs;
        if (!pending.retry || error?.code !== IPC_RATE_LIMIT_CODE ||
            !Number.isInteger(wait) || wait < 1 || wait > 1000) return true;

        // Reserve the slot until the next credit. No network reply can match
        // this local ID, and cancelling a profile also cancels its pending retry.
        const id = Symbol(key);
        const timer = setTimeout(() => {
            if (this.finish(key, id)) pending.retry();
        }, wait + 50);
        this.active.set(key, { id, timer });
        return false;
    }

    finish(key, id) {
        const pending = this.active.get(key);
        if (!pending || pending.id !== id) return false;
        clearTimeout(pending.timer);
        this.active.delete(key);
        return true;
    }

    cancel(key) {
        const pending = this.active.get(key);
        if (pending) this.finish(key, pending.id);
    }
}

function libraryPage(page, state) {
    return page === "main-page" && state === "empty" ? "no-history-found" : page;
}

// Match TrackRecType.from_platform, including YouTube Music's shared mix.
const mixSources = new Set(["youtube", "spotify", "deezer", "yandexmusic", "vkmusic", "tidal", "qobuz", "jiosaavn"]);
function mixSource(track) {
    const source = (track.source || "").toLowerCase().replace(/[_ ]/g, "");
    return source === "youtubemusic" ? "youtube" : source;
}

function songKey(track) {
    // The same song can have different encodings and playlist URLs.
    const source = mixSource(track);
    return source && track.identifier && mixSources.has(source)
        ? source + ":" + track.identifier : track.uri || track.trackId;
}

function uniqueSongs(ids, seen = new Set()) {
    const tracks = [];
    for (const id of Array.isArray(ids) ? ids : []) {
        if (typeof id !== "string" || !id) continue;
        try {
            const track = decode(id);
            const key = songKey(track);
            if (seen.has(key)) continue;
            seen.add(key);
            tracks.push(track);
        } catch {
            // A legacy or damaged item should not hide the rest of the list.
        }
    }
    return tracks;
}

class DashboardLibrary {
    constructor(player) {
        this.player = player;
        this.requests = new MusicRequests();
        this.home = document.getElementById("main-page");
        this.chart = document.getElementById("poland-top-tracks");
        this.chartExpires = 0;
        this.trackPageSequence = 0;
        this.history = [];
        this.remainingSeeds = [];
    }

    nextTrackPage() {
        return "track-page-" + ++this.trackPageSequence;
    }

    status(element, message = "", retry, error) {
        if (error?.code === IPC_RATE_LIMIT_CODE) message = localeTexts.ipcRateLimited;
        element.replaceChildren();
        element.hidden = !message;
        if (!message) return;
        const label = document.createElement("span");
        label.textContent = message;
        element.append(label);
        if (error && /^[A-Z_]{3,48}$/.test(error.code)) {
            const code = document.createElement("code");
            code.textContent = errorReference(error.code, error.reference);
            element.append(code);
        }
        if (retry) {
            const button = document.createElement("button");
            button.type = "button";
            button.textContent = localeTexts.library.retry;
            button.onclick = retry;
            element.append(button);
        }
    }

    loadHistory(automatic = false, allowRetry = true) {
        if (automatic) {
            for (const key of this.requests.active.keys()) {
                this.requests.cancel(key);
                if (key === this.chart.id) this.chartFailure({ code: "CHART_LOAD_INTERRUPTED" });
                if (key.startsWith("track-page-")) {
                    const region = document.getElementById(key);
                    if (region) this.recommendationFailure(key, region.dataset.seed, { code: "IPC_RECOMMENDATION_INTERRUPTED" });
                }
            }
            this.history = [];
            this.chartExpires = 0;
        }
        const retry = allowRetry ? () => this.player.selectedBot && this.loadHistory(false, false) : null;
        const id = this.requests.begin("profile", () => this.historyFailure({ code: "IPC_HISTORY_TIMEOUT" }), automatic, retry);
        if (id === null) return;
        this.requests.cancel("main-page");
        this.remainingSeeds = [];
        this.home.dataset.more = "false";
        this.home.dataset.state = "loading";
        this.home.querySelector("#history-tracks").replaceChildren();
        this.home.querySelector("#recommendation-tracks").replaceChildren();
        this.home.querySelector("#recommendation-section").hidden = true;
        this.status(document.getElementById("history-status"), localeTexts.library.loading);
        if (!automatic) this.player.send({ op: "initUser", requestId: id });
    }

    showHome() {
        // A slow profile must not take the listener away from another page.
        if ($("#bot-not-found, #main-page, #no-history-found").is(":visible") ||
            !$(".main-container .sections:visible").length) changePage("main-page");
    }

    historyFailure(error) {
        this.home.dataset.state = "error";
        this.status(document.getElementById("history-status"), localeTexts.library.historyFailed,
            () => this.loadHistory(), error);
        this.showHome();
    }

    receiveHistory(data) {
        if (!this.requests.receive("profile", data)) return;
        if (data.error || !Array.isArray(data.data?.history)) return this.historyFailure(data.error);
        this.player.userId = data.userId;
        this.history = uniqueSongs(data.data.history.slice(-25).reverse());
        if (this.player.currentTrack?.requester?.userId === data.userId &&
            this.player.currentTrack.trackId !== this.history[0]?.trackId) {
            this.prepend(this.player.currentTrack);
        }
        this.renderHistory();
        this.player.playlists = data.data.playlist || {};
        this.player.inboxes = data.data.inbox || [];
        this.player.updatePlaylistSelector();
        this.player.updateInboxList();
    }

    remember(track) {
        if (!track?.requester?.userId || track.requester.userId !== this.player.userId) return;
        if (!["empty", "ready"].includes(this.home.dataset.state)) return;
        if (this.history[0]?.trackId === track.trackId) return;
        this.prepend(track);
        this.renderHistory(true);
    }

    prepend(track) {
        const key = songKey(track);
        this.history = [track, ...this.history.filter(old => songKey(old) !== key)].slice(0, 25);
    }

    homeSeeds() {
        return this.history.filter(track => !track.isStream && track.identifier && mixSources.has(mixSource(track)))
            .map(track => track.trackId);
    }

    startMix(seeds) {
        if (!seeds.length || this.requests.active.has("main-page")) return;
        this.remainingSeeds = seeds.slice(1);
        this.attemptsLeft = 2;
        this.recommend("main-page", seeds[0]);
    }

    renderHistory(live = false) {
        const hasSongs = this.history.length > 0;
        this.home.dataset.state = hasSongs ? "ready" : "empty";
        this.status(document.getElementById("history-status"));
        document.getElementById("history-tracks").innerHTML = this.history.map(buildTrackCardHtml).join("");
        const seeds = this.homeSeeds();
        const list = this.home.querySelector("#recommendation-tracks");
        document.getElementById("recommendation-section").hidden = !seeds.length;
        if (!live || $("#no-history-found").is(":visible")) this.showHome();
        if (!seeds.length) {
            this.requests.cancel("main-page");
            this.remainingSeeds = [];
            this.home.dataset.more = "false";
            list.replaceChildren();
        } else if (!live || (!list.childElementCount && seeds[0] === this.history[0].trackId)) {
            this.startMix(seeds);
        }
    }

    recommend(page, trackId, allowRetry = true) {
        const region = document.getElementById(page);
        if (!region || !trackId) return;
        const retry = allowRetry ? () => this.player.selectedBot && this.recommend(page, trackId, false) : null;
        const requestId = this.requests.begin(page, () =>
            this.recommendationFailure(page, trackId, { code: "IPC_RECOMMENDATION_TIMEOUT" }), false, retry);
        if (requestId === null) return;
        region.dataset.seed = trackId;
        region.dataset.more = "false";
        region.querySelector(".loader").hidden = false;
        this.status(region.querySelector(".recommendation-status"));
        this.player.send({ op: "getRecommendation", trackId, callback: page, requestId });
    }

    recommendationFailure(page, seed, error) {
        const region = document.getElementById(page);
        if (!region) return;
        region.querySelector(".loader").hidden = true;
        const retry = !error && page === "main-page"
            ? () => this.startMix(this.remainingSeeds.length ? this.remainingSeeds : this.homeSeeds())
            : () => this.recommend(page, seed);
        this.status(region.querySelector(".recommendation-status"),
            error ? localeTexts.library.recommendationsFailed : localeTexts.library.noRecommendations,
            retry, error);
    }

    receiveRecommendations(data) {
        const page = data.callback;
        if (!this.requests.receive(page, data)) return;
        const region = document.getElementById(page);
        if (!region) return;
        const list = region.querySelector(".recommendation-tracks");
        const old = [...list.querySelectorAll("[data-id]")].map(el => el.dataset.id);
        const seen = new Set(uniqueSongs([...old, region.dataset.seed]).map(songKey));
        const additions = uniqueSongs(data.tracks, seen);
        // Only a genuinely empty home mix may move to another seed. Leave
        // errors, pagination and explicit song selections with their caller.
        if (page === "main-page" && !data.error && Array.isArray(data.tracks) &&
            !old.length && !additions.length && this.attemptsLeft && this.remainingSeeds.length) {
            this.attemptsLeft--;
            return this.recommend(page, this.remainingSeeds.shift());
        }
        region.querySelector(".loader").hidden = true;
        if (data.error || (!additions.length && !old.length)) {
            return this.recommendationFailure(page, region.dataset.seed, data.error);
        }
        list.insertAdjacentHTML("beforeend", additions.slice(0, maxRecommendationTracks - old.length).map(buildTrackCardHtml).join(""));
        region.dataset.more = String(additions.length > 0 && list.childElementCount < maxRecommendationTracks);
    }

    more(region) {
        if (region.dataset.more !== "true" || region.scrollTop + region.clientHeight < region.scrollHeight * 0.85) return;
        const seed = region.querySelector(".recommendation-tracks [data-id]:last-child");
        if (seed) this.recommend(region.id, seed.dataset.id);
    }

    renderRadioStations(bot = this.player.selectedBot) {
        const list = document.getElementById("radio-stations");
        if (!list) return;
        const stations = bot?.radioStations ?? [];
        const matches = matchRadioStations(stations, this.radioFilter, this.radioSearch, this.radioCountryNames);
        list.innerHTML = matches.map(({ name, genre, country, logo, trackId }) => {
            const artworkUrl = webUrl(logo);
            return buildTrackCardHtml({
                trackId, title: name, playOnClick: true,
                author: [radioCountryLabel(country, this.radioCountryNames), genre].filter(Boolean).join(" · "),
                artworkUrl: artworkUrl.startsWith("https:") ? artworkUrl : undefined,
                fallbackArtwork: radioCover(name),
            });
        }).join("");
        const labels = localeTexts.radio;
        const message = !bot ? labels.connecting : !stations.length ? labels.empty : labels.noMatches;
        this.status(document.getElementById("radio-status"), matches.length ? "" : message);
    }

    explore() {
        if (this.chartExpires > Date.now()) return;
        const requestId = this.requests.begin(this.chart.id, () => this.chartFailure({ code: "CHART_LOAD_TIMEOUT" }));
        if (requestId === null) return;
        this.status(document.getElementById("chart-status"), localeTexts.library.loading);
        this.player.send({ op: "getTracks", callback: this.chart.id, requestId });
    }

    chartFailure(error) {
        this.chart.querySelectorAll(".skeleton").forEach(item => item.remove());
        this.status(document.getElementById("chart-status"), localeTexts.library.chartFailed,
            () => this.explore(), error);
    }

    receiveChart(data) {
        if (!this.requests.finish(this.chart.id, data.requestId)) return;
        const tracks = uniqueSongs(data.tracks);
        if (!tracks.length || data.error) return this.chartFailure(data.error);
        this.chart.innerHTML = tracks.map(buildTrackCardHtml).join("");
        this.chartExpires = Date.now() + 3600_000;
        this.status(document.getElementById("chart-status"));
    }
}
