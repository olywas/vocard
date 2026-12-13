const SEARCH_CALLBACK = "search-result-tracks";
const MIN_AUTO_SEARCH_LENGTH = 3;
const SEARCH_DEBOUNCE_MS = 800;
const SEARCH_RESULT_REUSE_MS = 5_000;
const SEARCH_SOURCES = new Map([
    ["youtube", { label: "YouTube", color: "youtube" }],
    ["youtube-music", { label: "YouTube Music", color: "youtube" }],
    ["ytmusic", { label: "YouTube Music", color: "youtube" }],
    ["spotify", { label: "Spotify", color: "spotify" }],
    ["soundcloud", { label: "SoundCloud", color: "soundcloud" }],
    ["bandcamp", { label: "Bandcamp" }],
    ["deezer", { label: "Deezer" }],
    ["applemusic", { label: "Apple Music" }],
]);

function searchTrackRow(track) {
    const source = SEARCH_SOURCES.get(track.source);
    const label = source?.label ?? (track.source && track.source !== "http" ? track.source : localeTexts.search.link);
    const badge = `<span class="search-track-source" data-source="${source?.color ?? ""}">${escapeHtml(label)}</span>`;
    return `<button type="button" class="track-row">
        <span class="left">
            <img src="${escapeHtml(imageUrl(track.artworkUrl, "/static/img/notFound.png"))}" alt="">
            <span class="track-info">
                <span class="title">${escapeHtml(track.title)}</span>
                <span class="description">${escapeHtml(track.author)}</span>
            </span>
        </span>
        <span class="search-track-details">
            ${badge}
            <span>${track.isStream ? escapeHtml(localeTexts.live) : msToReadableTime(track.length)}</span>
        </span>
    </button>`;
}

class DashboardSearch {
    constructor(player) {
        this.player = player;
        this.elements = {
            input: document.getElementById("search-query"),
            submit: document.getElementById("search-submit"),
            close: document.getElementById("search-close"),
            message: document.getElementById("search-message"),
            count: document.getElementById("result-count"),
            addAll: document.getElementById("add-all-tracks-btn"),
            results: document.getElementById(SEARCH_CALLBACK),
        };
        this.nextRequestId = 0;
        this.waitingForBot = false;
        this.query = "";
        this.request = null;
        this.debounce = null;
        this.timeout = null;
        this.spotify = new DashboardSpotifyImport(this);

        const { input, submit, close } = this.elements;
        input.addEventListener("input", () => {
            const query = input.value.trim();
            if (this.spotify.intercept(query)) {
                this.query = query;
                return;
            }
            if (query === this.query) return;
            this.query = query;
            this.clear();
            if (query.length >= MIN_AUTO_SEARCH_LENGTH) {
                this.debounce = setTimeout(() => this.search(), SEARCH_DEBOUNCE_MS);
            } else {
                this.dismiss();
            }
        });
        input.addEventListener("keydown", event => {
            if (event.key === "Enter") {
                event.preventDefault();
                this.search();
            }
        });
        submit.addEventListener("click", () => this.search());
        close.addEventListener("click", () => this.close());
        document.addEventListener("keydown", event => {
            if (event.key === "Escape" && $(".search-result").is(":visible")) this.close();
        });
    }

    setMessage(text) {
        this.elements.message.textContent = text;
        this.elements.message.hidden = !text;
    }

    cancelPending() {
        clearTimeout(this.debounce);
        clearTimeout(this.timeout);
        this.request = null;
        $("#search-loader").hide();
    }

    clear() {
        this.waitingForBot = false;
        this.cancelPending();
        this.player.searchList = [];
        this.elements.results.replaceChildren();
        this.elements.results.scrollTop = 0;
        this.elements.addAll.hidden = true;
        this.elements.count.textContent = localeTexts.search.results;
        this.setMessage("");
    }

    dismiss() {
        this.waitingForBot = false;
        clearTimeout(this.debounce);
        $(".search-result").hide();
    }

    resume() {
        if (this.waitingForBot) this.search();
    }

    close() {
        this.dismiss();
        this.elements.input.focus();
    }

    reopen() {
        if (this.request && !this.isCurrentRequest(this.request)) {
            this.clear();
            return;
        }
        if (this.player.searchList.length || !this.elements.message.hidden) {
            $(".search-result").css("display", "flex");
        }
    }

    isCurrentRequest(request) {
        return request.connection === this.player.socket.socket && request.bot === this.player.selectedBot;
    }

    search() {
        const query = this.elements.input.value.trim();
        this.query = query;
        clearTimeout(this.debounce);
        if (!query) {
            this.clear();
            this.dismiss();
            return;
        }
        if (this.spotify.intercept(query)) return;

        $(".search-result").css("display", "flex");
        const { request } = this;
        const { socket, selectedBot } = this.player;
        const connection = socket.socket;
        const connected = connection?.readyState === WebSocket.OPEN && selectedBot;
        if (connected && request?.query === query && this.isCurrentRequest(request) &&
            (request.reuseUntil === undefined || performance.now() < request.reuseUntil)) {
            return;
        }

        this.clear();
        if (!connected) {
            this.waitingForBot = true;
            this.setMessage(this.player.botIssue || localeTexts.search.connecting);
            return;
        }

        const requestId = ++this.nextRequestId;
        this.request = { requestId, query, connection, bot: selectedBot };
        $("#search-loader").show();
        this.setMessage(localeTexts.search.loading);
        this.player.send({ op: "getTracks", query, source: "all", requestId, callback: SEARCH_CALLBACK });
        this.timeout = setTimeout(() => {
            this.cancelPending();
            this.setMessage(localeTexts.search.errors.SEARCH_TIMEOUT);
        }, 25_000);
    }

    receive(data) {
        const { request } = this;
        if (!request || data.requestId !== request.requestId || request.reuseUntil !== undefined) return;
        if (!this.isCurrentRequest(request)) {
            this.clear();
            return;
        }
        const partial = data.partial === true;
        if (!partial) this.cancelPending();

        const tracks = Array.isArray(data.tracks) ? data.tracks : [];
        const seen = new Set(this.player.searchList);
        for (const encoded of tracks) {
            if (seen.has(encoded)) continue;
            let track;
            try {
                track = decode(encoded);
            } catch (error) {
                console.warn("Could not decode search result", error);
                continue;
            }
            this.elements.results.insertAdjacentHTML("beforeend", searchTrackRow(track));
            this.player.searchList.push(encoded);
            seen.add(encoded);
        }

        const count = this.player.searchList.length;
        this.elements.count.textContent = `${localeTexts.resultsFoundCount}: ${count}`;
        this.elements.addAll.hidden = count === 0;
        const messages = partial ? [localeTexts.search.loading] : [];
        for (const [source, code] of Object.entries(data.errors ?? {})) {
            if (source === "spotify" && code === "SEARCH_SPOTIFY_UNCONFIGURED" && count > 0) continue;
            const reference = data.errorIds?.[source];
            if (source === "query" && code === IPC_RATE_LIMIT_CODE) {
                messages.push(ipcRateLimitMessage(reference));
                continue;
            }
            const errors = localeTexts.search.errors;
            if (source === "query" && code === "SEARCH_INVALID_QUERY") {
                messages.push(errors.SEARCH_INVALID_QUERY);
                continue;
            }
            const label = source === "link" ? localeTexts.search.link : SEARCH_SOURCES.get(source)?.label;
            if (!label) continue;
            const text = Object.hasOwn(errors, code) ? errors[code] : errors.SEARCH_SOURCE_FAILED;
            const message = formatString(localeTexts.search.sourceError, label, text);
            messages.push(typeof reference === "string" && /^[a-f0-9]{32}$/.test(reference)
                ? `${message} (${code} · ${reference})`
                : message);
        }
        this.setMessage(messages.join("\n") || (count ? "" : localeTexts.search.empty));
        if (!partial && count && messages.length === 0) {
            this.request = { ...request, reuseUntil: performance.now() + SEARCH_RESULT_REUSE_MS };
        }
    }
}
