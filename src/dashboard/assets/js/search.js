const SEARCH_CALLBACK = "search-result-tracks";
const MIN_AUTO_SEARCH_LENGTH = 3;
const SEARCH_DEBOUNCE_MS = 800;
const SEARCH_RESULT_REUSE_MS = 5_000;
const SEARCH_SELECTION_TIMEOUT_MS = 15_000;
const LINK_DROP_FORMATS = ["text/uri-list", "text/x-moz-url", "text/plain"];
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
    return `<div class="track-row">
        <button type="button" class="search-track-select">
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
        </button>
        ${trackActionsHtml(track)}
    </div>`;
}

function spotifyTrackLink(query) {
    const uri = /^spotify:track:([A-Za-z0-9]{22})$/i.exec(query);
    const url = /^(?:https:\/\/)?(?:www\.)?open\.spotify\.com\/(?:intl-[a-z]{2}(?:-[a-z]{2})?\/)?(?:embed\/)?track\/([A-Za-z0-9]{22})\/?(?:[?#][^\s]*)?$/i.exec(query);
    const id = (uri ?? url)?.[1];
    return id ? `https://open.spotify.com/track/${id}` : null;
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
        this.waitingQueueTrack = false;
        this.query = "";
        this.inputRevision = 0;
        this.request = null;
        this.selection = null;
        this.debounce = null;
        this.timeout = null;
        this.spotify = new DashboardSpotifyImport(this);

        const { input, submit, close, results, addAll } = this.elements;
        input.addEventListener("input", () => {
            const query = input.value.trim();
            const changed = this.setQuery(query);
            if (this.spotify.intercept(query) || !changed) return;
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
        results.addEventListener("click", event => {
            if (event.target.closest(".track-actions")) return;
            const row = event.target.closest(".track-row");
            if (!row) return;
            const track = this.player.searchList[Array.prototype.indexOf.call(results.children, row)];
            if (track) this.selectTracks([track]);
        });
        addAll.addEventListener("click", () => this.selectTracks(this.player.searchList));
        document.addEventListener("keydown", event => {
            if (event.key === "Escape" && $(".search-result").is(":visible")) this.close();
        });
        this.bindLinkDrop();
    }

    bindLinkDrop() {
        const searchBar = document.getElementById("search-bar");
        const queuePanel = document.getElementById("playback-queue-panel");
        let internalDrag = false;
        let target = null;
        const highlight = next => {
            if (next === target) return;
            target?.classList.remove("spotify-drop-active");
            next?.classList.add("spotify-drop-active");
            target = next;
        };
        const formats = event => {
            const types = Array.from(event.dataTransfer?.types ?? []);
            return internalDrag || types.includes("Files") ? [] : LINK_DROP_FORMATS.filter(type => types.includes(type));
        };
        const endDrag = () => {
            internalDrag = false;
            highlight(null);
        };
        const modalIsOpen = () => document.querySelector(".modal-background:not(dialog), dialog[open]");
        document.addEventListener("dragstart", () => { internalDrag = true; }, true);
        document.addEventListener("dragend", endDrag, true);
        document.addEventListener("dragover", event => {
            if (!formats(event).length) return;
            if (modalIsOpen()) {
                highlight(null);
                if (!event.target.closest("input, textarea, [contenteditable]")) event.preventDefault();
                return;
            }
            event.preventDefault();
            event.dataTransfer.dropEffect = "copy";
            highlight(queuePanel.contains(event.target) ? queuePanel : searchBar);
        }, true);
        document.addEventListener("dragleave", event => {
            if (!event.relatedTarget && (event.target === document.documentElement || event.target === document.body ||
                event.clientX <= 0 || event.clientY <= 0 || event.clientX >= document.documentElement.clientWidth ||
                event.clientY >= document.documentElement.clientHeight)) highlight(null);
        }, true);
        document.addEventListener("drop", event => {
            const types = formats(event);
            endDrag();
            if (!types.length) return;
            if (modalIsOpen()) {
                if (!event.target.closest("input, textarea, [contenteditable]")) event.preventDefault();
                return;
            }
            const candidates = types.flatMap(type => event.dataTransfer.getData(type).split(/\r?\n/))
                .filter(line => !line.trimStart().startsWith("#")).flatMap(line => line.trim().split(/\s+/));
            const link = candidates.map(candidate => spotifyPlaylistLink(candidate) ?? spotifyTrackLink(candidate)).find(Boolean);
            if (link || types.some(type => type !== "text/plain") ||
                candidates.some(candidate => /^(?:[a-z][a-z\d+.-]*:\/\/|spotify:)/i.test(candidate))) {
                event.preventDefault();
            }
            if (!link) return;
            const onQueue = queuePanel.contains(event.target);
            if (onQueue && (this.waitingQueueTrack ||
                (this.request?.queueTrack && this.isCurrentRequest(this.request)) ||
                (this.selection && this.isCurrentRequest(this.selection)) || this.spotify.pending?.destination === "queue")) {
                if (this.query !== link) this.player.tm.showToast("info", localeTexts.search.queueBusy);
                return;
            }
            this.elements.input.value = link;
            this.search({ queueTrack: onQueue && !spotifyPlaylistLink(link) });
        }, true);
    }

    setQuery(query) {
        if (query === this.query) return false;
        this.query = query;
        this.inputRevision++;
        this.releaseSelection();
        return true;
    }

    inputContext() {
        return { query: this.elements.input.value.trim(), revision: this.inputRevision };
    }

    isCurrentInput({ query, revision }) {
        return revision === this.inputRevision && query === this.elements.input.value.trim();
    }

    clearUsedInput(context) {
        if (!this.isCurrentInput(context)) return;
        this.elements.input.value = "";
        this.setQuery("");
        this.clear();
        this.dismiss();
    }

    selectTracks(tracks, type = "addToQueue", context = this.inputContext()) {
        if (!tracks.length || !this.isCurrentInput(context) || this.selection) return;
        const connection = this.player.socket.socket;
        const bot = this.player.selectedBot;
        if (connection?.readyState !== WebSocket.OPEN || !bot) {
            this.player.tm.showToast("error", this.player.botIssue || localeTexts.search.connecting);
            return;
        }
        const selection = { ...context, connection, bot, tracks: [...tracks] };
        this.selection = selection;
        selection.timer = setTimeout(() => this.selectionFailed(localeTexts.search.queueUnconfirmed), SEARCH_SELECTION_TIMEOUT_MS);
        try {
            this.player.send({ op: "addTracks", tracks: selection.tracks, type });
        } catch {
            this.selectionFailed(localeTexts.search.queueUnconfirmed);
            return;
        }
        this.dismiss();
    }

    releaseSelection() {
        clearTimeout(this.selection?.timer);
        this.selection = null;
    }

    selectionFailed(message) {
        const selection = this.selection;
        this.releaseSelection();
        if (!selection || !this.isCurrentInput(selection)) return;
        this.setMessage(message);
        this.reopen();
    }

    selectionAdded({ requesterId, tracks }) {
        const selection = this.selection;
        if (!selection || requesterId == null || String(requesterId) !== String(this.player.userId) ||
            !this.isCurrentRequest(selection) || !tracks.length || !tracks.every(track => selection.tracks.includes(track))) return;
        this.releaseSelection();
        this.clearUsedInput(selection);
    }

    connectionChanged() {
        this.spotify.connectionChanged();
        if (this.selection && !this.isCurrentRequest(this.selection)) this.selectionFailed(localeTexts.search.queueUnconfirmed);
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
        this.waitingQueueTrack = false;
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
        this.waitingQueueTrack = false;
        clearTimeout(this.debounce);
        $(".search-result").hide();
    }

    resume() {
        if (this.waitingForBot) this.search({ queueTrack: this.waitingQueueTrack });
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

    search({ queueTrack = false } = {}) {
        const query = this.elements.input.value.trim();
        this.setQuery(query);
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
        if (connected && request?.query === query && request.queueTrack === queueTrack && this.isCurrentRequest(request) &&
            (request.reuseUntil === undefined || performance.now() < request.reuseUntil)) {
            return;
        }

        this.clear();
        if (!connected) {
            this.waitingForBot = true;
            this.waitingQueueTrack = queueTrack;
            this.setMessage(this.player.botIssue || localeTexts.search.connecting);
            return;
        }

        const requestId = ++this.nextRequestId;
        this.request = { requestId, query, connection, bot: selectedBot, queueTrack };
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
            this.request = { ...request, queueTrack: false, reuseUntil: performance.now() + SEARCH_RESULT_REUSE_MS };
            if (request.queueTrack && count === 1) this.selectTracks(this.player.searchList);
        }
    }
}
