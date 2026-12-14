const SPOTIFY_REQUEST_TIMEOUT = 60_000;
const SPOTIFY_REFERENCE = /^[a-f0-9]{32}$/;
const SPOTIFY_PLAYLIST_ID = /^\d{1,20}$/;
const PLAYLIST_TRACK_VERSION = /^[a-f0-9]{64}$/;

function spotifyPlaylistLink(query) {
    const uri = /^spotify:playlist:([A-Za-z0-9]{22})$/i.exec(query);
    const url = /^(?:https:\/\/)?(?:www\.)?open\.spotify\.com\/(?:intl-[a-z]{2}(?:-[a-z]{2})?\/)?(?:embed\/)?(?:user\/[^/?#\\\s]+\/)?playlist\/([A-Za-z0-9]{22})\/?(?:[?#][^\s]*)?$/i.exec(query);
    const id = (uri ?? url)?.[1];
    return id ? `https://open.spotify.com/playlist/${id}` : null;
}

function spotifyCount(value) {
    return Number.isSafeInteger(value) && value >= 0 ? value : 0;
}

function isSpotifyOnlinePlaylist(playlist) {
    return playlist?.type === "link" && (typeof playlist.spotifyId === "string" && /^[A-Za-z0-9]{22}$/.test(playlist.spotifyId) ||
        !!spotifyPlaylistLink(playlist.uri));
}

function spotifyPlaylistImporter(playlist) {
    return typeof playlist.importedByName === "string" ? playlist.importedByName.trim() : "";
}

function spotifyPlaylistPeopleHtml(playlist) {
    const copy = localeTexts.spotifyImport;
    const name = typeof playlist.spotifyOwnerName === "string" ? playlist.spotifyOwnerName.trim() : "";
    const href = /^https:\/\/open\.spotify\.com\/user\/([A-Za-z\d_.~%+-]+)\/?(?:[?#][^\s]*)?$/i.exec(playlist.spotifyOwnerUrl);
    const profile = href && webUrl("https://open.spotify.com/user/" + href[1]);
    const owner = profile?.startsWith("https://open.spotify.com/user/") && name
        ? `<a href="${escapeHtml(profile)}" target="_blank" rel="noopener noreferrer">${escapeHtml(name)}</a>`
        : escapeHtml(name || copy.unknown);
    return `<div><dt>${escapeHtml(copy.owner)}</dt><dd>${owner}</dd></div>
        <div><dt>${escapeHtml(copy.importedBy)}</dt><dd>${escapeHtml(spotifyPlaylistImporter(playlist) || copy.unknown)}</dd></div>`;
}

function spotifyErrorText(code, reference, fallback = "SPOTIFY_IMPORT_FAILED") {
    if (code === IPC_RATE_LIMIT_CODE) return ipcRateLimitMessage(reference);
    const { errors } = localeTexts.spotifyImport;
    const knownCode = typeof code === "string" && Object.hasOwn(errors, code) ? code : fallback;
    return `${errors[knownCode]} (${errorReference(knownCode, reference)})`;
}

function updateAddSelected(button, count, enabled) {
    const copy = localeTexts.spotifyImport;
    button.textContent = formatString(copy.addSelectedCount, count);
    button.disabled = !enabled || !count;
}

function updateSavedPlaylistSelection(page, busy) {
    const button = page?.querySelector(".playlist-add-selected");
    if (!button) return;
    if (busy === undefined) busy = button.getAttribute("aria-busy") === "true";
    button.setAttribute("aria-busy", String(busy));
    updateAddSelected(button, page.querySelectorAll(".playlist-track-choice:checked").length, !busy);
}

function replaceUserPlaylistPage(id, playlist) {
    const pageId = `playlist-page-${id}`;
    const page = document.getElementById(pageId);
    if (!page) return;
    const display = page.style.display;
    const scrollTop = page.scrollTop;
    const wasBusy = page.querySelector(".playlist-add-selected")?.getAttribute("aria-busy") === "true";
    const previousStatus = page.querySelector(".playlist-operation-status");
    const savedChoices = new Map();
    const selectionKey = ({ dataset }) => dataset.spotifyTrackId ? `spotify:${dataset.spotifyTrackId}` : dataset.id;
    for (const row of page.querySelectorAll(".track-row:has(.playlist-track-choice)")) {
        const input = row.querySelector(".playlist-track-choice");
        const key = selectionKey(row);
        const choices = savedChoices.get(key) ?? [];
        choices.push({ checked: input.checked, focused: input === document.activeElement });
        savedChoices.set(key, choices);
    }

    page.outerHTML = buildPlaylistHtml(id, playlist, "user-playlist");
    const updated = document.getElementById(pageId);
    updated.style.display = display;
    const status = updated.querySelector(".playlist-operation-status");
    if (status && previousStatus?.textContent) {
        status.textContent = previousStatus.textContent;
        status.hidden = previousStatus.hidden;
        if (previousStatus.dataset.queueResult === "true") status.dataset.queueResult = "true";
    }
    for (const row of updated.querySelectorAll(".track-row:has(.playlist-track-choice)")) {
        const choice = savedChoices.get(selectionKey(row))?.shift();
        if (!choice) continue;
        const input = row.querySelector(".playlist-track-choice");
        input.checked = choice.checked;
        if (choice.focused) input.focus({ preventScroll: true });
    }
    updateSavedPlaylistSelection(updated, wasBusy);
    updated.scrollTop = scrollTop;
}

class DashboardSpotifyImport {
    constructor(search) {
        this.search = search;
        this.player = search.player;
        this.draft = null;
        this.pending = null;
    }

    intercept(query) {
        const canonical = spotifyPlaylistLink(query);
        if (!canonical) return false;
        if (this.draft || spotifyPlaylistLink(this.pending?.input?.query ?? "") === canonical) return true;

        this.search.clear();
        this.search.dismiss();
        const template = document.getElementById("spotify-import-template");
        const dialog = template.content.firstElementChild.cloneNode(true);
        const control = name => dialog.querySelector(`#spotify-import-${name}`);
        const draft = {
            query: canonical, input: this.search.inputContext(), dialog,
            title: control("title"), state: control("state"), tracks: control("tracks"),
            retry: control("retry"), save: control("save"), all: control("queue-all"), selected: control("queue-selected"),
            cancel: control("cancel"), people: control("people"),
        };
        this.draft = draft;
        control("close").addEventListener("click", () => this.close(draft));
        draft.cancel.addEventListener("click", () => this.close(draft));
        dialog.addEventListener("cancel", event => {
            event.preventDefault();
            this.close(draft);
        });
        dialog.addEventListener("click", event => {
            if (event.target === dialog) this.close(draft);
        });
        draft.retry.addEventListener("click", () => this.preview(draft));
        draft.save.addEventListener("click", () => this.commit(draft, "new"));
        draft.all.addEventListener("click", () => this.commit(draft, "queue"));
        draft.selected.addEventListener("click", () => {
            const indices = this.selectedIndices(draft);
            if (indices.length) this.commit(draft, "queue", indices);
        });
        draft.tracks.addEventListener("change", () => this.updateActions(draft));
        document.body.append(dialog);
        dialog.showModal();
        this.preview(draft);
        return true;
    }

    close(draft) {
        if (this.draft !== draft) return;
        this.draft = null;
        clearTimeout(draft.request?.timer);
        draft.dialog.close();
        draft.dialog.remove();
    }

    selectedIndices(draft) {
        return Array.from(draft.tracks.querySelectorAll('input[type="checkbox"]:checked'), input => Number(input.value));
    }

    updateActions(draft) {
        const busy = this.pending?.draft === draft;
        const enabled = Boolean(draft.previewId) && !busy;
        draft.save.disabled = !enabled;
        draft.all.disabled = !enabled;
        updateAddSelected(draft.selected, this.selectedIndices(draft).length, enabled);
        for (const input of draft.tracks.querySelectorAll('input[type="checkbox"]')) input.disabled = busy || Boolean(draft.finished);
    }

    beginRequest(onTimeout) {
        const connection = this.player.socket.socket;
        const bot = this.player.selectedBot;
        if (connection?.readyState !== WebSocket.OPEN || !bot) return null;

        const random = new Uint32Array(2);
        crypto.getRandomValues(random);
        const requestId = (random[0] & 0x1fffff) * 0x100000000 + random[1] || 1;
        return { connection, bot, requestId, timer: setTimeout(onTimeout, SPOTIFY_REQUEST_TIMEOUT) };
    }

    preview(draft) {
        if (this.draft !== draft || draft.request) return;
        draft.previewId = null;
        draft.tracks.replaceChildren();
        draft.people.hidden = true;
        draft.retry.hidden = true;
        this.updateActions(draft);
        draft.state.textContent = localeTexts.spotifyImport.previewLoading;
        const request = this.beginRequest(() => this.previewError(draft, "SPOTIFY_IMPORT_TIMEOUT"));
        if (!request) return this.previewError(draft, "SPOTIFY_IMPORT_UNAVAILABLE");
        draft.request = request;
        try {
            this.player.send({ op: "updatePlaylist", type: "previewSpotify", query: draft.query, requestId: request.requestId });
        } catch {
            this.previewError(draft, "SPOTIFY_IMPORT_UNAVAILABLE");
        }
    }

    previewError(draft, code, reference) {
        clearTimeout(draft.request?.timer);
        draft.request = null;
        draft.previewId = null;
        draft.tracks.replaceChildren();
        draft.people.hidden = true;
        this.updateActions(draft);
        draft.state.textContent = spotifyErrorText(code, reference);
        draft.retry.hidden = false;
    }

    showPreview(draft, data) {
        if (typeof data.previewId !== "string" || !SPOTIFY_REFERENCE.test(data.previewId) ||
            typeof data.name !== "string" || !Array.isArray(data.tracks) || data.tracks.length === 0) {
            this.previewError(draft, "SPOTIFY_IMPORT_FAILED");
            return;
        }

        draft.previewId = data.previewId;
        draft.title.textContent = data.name;
        draft.people.innerHTML = spotifyPlaylistPeopleHtml(data);
        draft.people.hidden = false;
        draft.state.textContent = formatString(localeTexts.spotifyImport.previewReady, data.tracks.length, spotifyCount(data.skipped));
        data.tracks.forEach((encoded, index) => {
            let track;
            try {
                track = decode(encoded);
            } catch {
                return;
            }
            const label = document.createElement("label");
            label.className = "spotify-import-track";
            const input = document.createElement("input");
            input.type = "checkbox";
            input.value = String(index);
            const text = document.createElement("span");
            text.textContent = track.author ? `${track.title} · ${track.author}` : track.title;
            label.append(input, text);
            draft.tracks.append(label);
        });
        this.updateActions(draft);
    }

    commit(draft, playlistId, indices) {
        if (this.draft !== draft || !draft.previewId) return;
        const operation = { op: playlistId === "queue" ? "addTracks" : "updatePlaylist", type: "importSpotify", playlistId,
            previewId: draft.previewId };
        if (indices) operation.indices = indices;
        if (this.pending) {
            draft.state.textContent = spotifyErrorText("SPOTIFY_IMPORT_BUSY");
            return;
        }
        this.sendChange(operation, draft.input, false, draft);
    }

    sync(playlistId) {
        const id = String(playlistId ?? "");
        if (this.pending || !SPOTIFY_PLAYLIST_ID.test(id) || !isSpotifyOnlinePlaylist(this.player.playlists[id])) return;
        this.sendChange({ op: "updatePlaylist", type: "syncSpotify", playlistId: id });
    }

    queuePlaylist(playlistId, indices) {
        const id = String(playlistId ?? "");
        const playlist = this.player.playlists[id];
        if (this.pending || !SPOTIFY_PLAYLIST_ID.test(id) || !playlist || indices?.length === 0) return;
        const operation = { op: "addTracks", type: "queuePlaylist", playlistId: id };
        if (indices) operation.indices = indices;
        if (Number.isSafeInteger(playlist.syncedAt)) operation.syncedAt = playlist.syncedAt;
        if (indices && typeof playlist.tracksVersion === "string" && PLAYLIST_TRACK_VERSION.test(playlist.tracksVersion)) {
            operation.tracksVersion = playlist.tracksVersion;
        }
        const needsVersion = indices && operation.syncedAt === undefined && operation.tracksVersion === undefined;
        return this.sendChange(operation, undefined, needsVersion);
    }

    savedSelectionChanged(page) {
        updateSavedPlaylistSelection(page);
        const status = page.querySelector(".playlist-operation-status");
        const pending = this.pending;
        if (pending?.destination === "queue" && pending.playlistId === page.dataset.id) {
            pending.selectionChanged = true;
        }
        if (status?.dataset.queueResult !== "true") return;
        delete status.dataset.queueResult;
        status.textContent = "";
        status.hidden = true;
    }

    async sendChange(operation, input, needsVersion = false, draft = null) {
        const context = { destination: operation.op === "addTracks" ? "queue" : operation.playlistId,
            input, draft, sync: operation.type === "syncSpotify", playlistId: operation.playlistId };
        const request = this.beginRequest(() => this.changeError(context, "SPOTIFY_IMPORT_TIMEOUT"));
        if (!request) return this.changeError(context, "SPOTIFY_IMPORT_UNAVAILABLE");
        const pending = { ...request, ...context };
        this.pending = pending;
        const copy = localeTexts.spotifyImport;
        const loading = context.sync ? copy.syncLoading : context.destination === "queue" ? copy.queueLoading : copy.loading;
        this.showStatus(context, loading, { busy: true });
        if (needsVersion) {
            try {
                const page = document.getElementById(`playlist-page-${operation.playlistId}`);
                const rows = page?.querySelectorAll(".track-rows .track-row") ?? [];
                const tracks = Array.from(rows, row => row.dataset.id);
                if (!tracks.length || tracks.some(track => !track)) {
                    throw new Error("Playlist tracks are unavailable");
                }
                const encoded = new TextEncoder().encode(tracks.join("\0") + "\0");
                const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", encoded));
                operation.tracksVersion = Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("");
            } catch {
                if (this.pending === pending) this.changeError(context, "SPOTIFY_IMPORT_FAILED");
                return;
            }
        }
        if (this.pending !== pending || !this.search.isCurrentRequest(pending)) return;
        try {
            this.player.send({ ...operation, requestId: request.requestId });
        } catch {
            this.changeError(context, "SPOTIFY_IMPORT_UNAVAILABLE");
        }
    }

    showStatus(context, message, { busy = false, queueResult = false } = {}) {
        if (context.draft && this.draft === context.draft) {
            context.draft.state.textContent = message;
            this.updateActions(context.draft);
            return;
        }
        if (SPOTIFY_PLAYLIST_ID.test(context.playlistId)) {
            const page = document.getElementById(`playlist-page-${context.playlistId}`);
            updateSavedPlaylistSelection(page, busy);
            const status = page?.querySelector(".playlist-operation-status");
            if (status) {
                const obsolete = queueResult && context.selectionChanged;
                status.textContent = obsolete ? "" : message;
                status.hidden = Boolean(obsolete);
                if (queueResult && !obsolete) status.dataset.queueResult = "true";
                else delete status.dataset.queueResult;
            }
        }
        if (!context.input || !this.search.isCurrentInput(context.input)) return;
        this.search.setMessage(message);
        this.search.reopen();
    }

    changeError(context, code, reference) {
        clearTimeout(this.pending?.timer);
        this.pending = null;
        const message = spotifyErrorText(code, reference);
        if (context.draft && this.draft === context.draft && code === "SPOTIFY_IMPORT_EXPIRED") {
            this.previewError(context.draft, code, reference);
        } else {
            this.showStatus(context, message, { queueResult: context.destination === "queue" });
        }
        this.player.tm.showToast("error", message);
    }

    connectionChanged() {
        const { draft, pending } = this;
        if (draft && (draft.previewId || draft.request) && !this.search.isCurrentRequest(draft.request ?? draft.connection)) {
            this.previewError(draft, "SPOTIFY_IMPORT_UNAVAILABLE");
        }
        if (pending && !this.search.isCurrentRequest(pending)) {
            this.changeError(pending, "SPOTIFY_IMPORT_UNAVAILABLE");
        }
    }

    receive(data) {
        const userId = this.player.userId;
        if (userId && data.userId != null && String(data.userId) !== String(userId)) return;
        const playlistId = String(data.playlistId ?? "");
        if (data.status === "spotifySynced") {
            if (SPOTIFY_PLAYLIST_ID.test(playlistId) && isSpotifyOnlinePlaylist(this.player.playlists[playlistId])) {
                this.applyPlaylist(playlistId, data.data);
            }
            return;
        }
        if (!Number.isSafeInteger(data.requestId) || data.requestId <= 0 || (userId && data.userId == null)) return;

        const { draft, pending } = this;
        if (draft?.request?.requestId === data.requestId && this.search.isCurrentRequest(draft.request)) {
            const request = draft.request;
            clearTimeout(request.timer);
            draft.request = null;
            if (data.status === "spotifyPreview") {
                draft.connection = request;
                this.showPreview(draft, data);
            } else {
                this.previewError(draft, data.code, data.reference);
            }
            return;
        }
        if (!pending || pending.requestId !== data.requestId || !this.search.isCurrentRequest(pending)) return;
        if (data.status !== "spotifyImported") return this.changeError(pending, data.code, data.reference);

        if (pending.destination === "queue" ? playlistId !== "queue" :
            (!SPOTIFY_PLAYLIST_ID.test(playlistId) || (pending.sync && playlistId !== pending.destination) ||
                !this.applyPlaylist(playlistId, data.data))) {
            return this.changeError(pending, "SPOTIFY_IMPORT_FAILED");
        }
        clearTimeout(pending.timer);
        this.pending = null;
        const copy = localeTexts.spotifyImport;
        const summary = pending.sync ? copy.syncSuccess : pending.destination === "queue" ? copy.queueSuccess : copy.saveSuccess;
        const message = formatString(summary, spotifyCount(data.count), spotifyCount(data.skipped));
        if (pending.draft && this.draft === pending.draft) {
            pending.draft.finished = true;
            pending.draft.previewId = null;
            pending.draft.cancel.textContent = copy.close;
            this.showStatus(pending, message);
        } else if (!pending.input) {
            this.showStatus(pending, message, { queueResult: pending.destination === "queue" });
        }
        if (pending.input) this.search.clearUsedInput(pending.input);
        this.player.tm.showToast("success", message);
    }

    applyPlaylist(id, playlist) {
        if (!isSpotifyOnlinePlaylist(playlist) || typeof playlist.name !== "string" || !Array.isArray(playlist.tracks)) return false;
        if (this.player.playlists[id]?.syncedAt > playlist.syncedAt) return true;
        replaceUserPlaylistPage(id, playlist);
        const active = document.querySelector("#playlist-selector .menu-btn.active")?.id;
        this.player.playlists[id] = playlist;
        this.player.updatePlaylistSelector();
        if (active) document.getElementById(active)?.classList.add("active");
        return true;
    }
}
