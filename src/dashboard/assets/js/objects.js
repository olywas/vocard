const EFFECT_ICONS = {
    none: {
        text: localeTexts.effects.tags.none,
        icon: "block",
    },
    karaoke: {
        text: localeTexts.effects.tags.karaoke,
        icon: "mic_external_on",
    },
    tremolo: {
        text: localeTexts.effects.tags.tremolo,
        icon: "earthquake",
    },
    vibrato: {
        text: localeTexts.effects.tags.vibrato,
        icon: "vibration",
    },
    rotation: {
        text: localeTexts.effects.tags.rotation,
        icon: "360",
    },
    distortion: {
        text: localeTexts.effects.tags.distortion,
        icon: "adaptive_audio_mic",
    },
    lowpass: {
        text: localeTexts.effects.tags.lowpass,
        icon: "adaptive_audio_mic",
    },
    nightcore: {
        text: localeTexts.effects.tags.nightcore,
        icon: "dark_mode",
    },
    "8d": {
        text: localeTexts.effects.tags.eightD,
        icon: "360",
    },
    vaporwave: {
        text: localeTexts.effects.tags.vaporwave,
        icon: "block",
    },
};

class Timer {
    constructor(callback, interval) {
        this.callback = callback;
        this.interval = interval;
        this.timerId = null;
        this.isRunning = false;
    }

    start() {
        if (!this.isRunning) {
            this.isRunning = true;
            this.timerId = setInterval(() => {
                this.callback();
            }, this.interval);
        }
    }

    stop() {
        if (this.isRunning) {
            clearInterval(this.timerId);
            this.timerId = null;
            this.isRunning = false;
        }
    }

    getIsRunning() {
        return this.isRunning;
    }
}

const MAX_PENDING_TOASTS = 10;

class ToastManager {
    constructor(player) {
        this.player = player;
        this.queue = [];
        this.isShowing = false;
        this.fancyAlerts = {
            show: function (options) {
                var $alert = $(`
                    <div class="alert-msg ${options.type}">
                        <div class="">
                            <img class="alert-msg--icon" src="${escapeHtml(imageUrl(options.avatarUrl, "/static/img/notFound.png"))}">
                            <div class="alert-msg--content">
                                <p class="alert-msg--words">${escapeHtml(options.msg)}</p>
                            </div>
                        </div>
                    </div>
                `);

                $(".control-container").prepend($alert);
                setTimeout(function () {
                    $alert.addClass("alert-msg__active");
                }, 100);

                setTimeout(function () {
                    $alert.addClass("alert-msg__extended");
                }, 500);

                if (options.timeout) {
                    this.hide(options.timeout);
                }

                $alert.on("fancyAlertClosed", function () {
                    options.onClose();
                });
            },
            hide: function (_delay) {
                var delay = _delay || 0;

                var $alert = $(".alert-msg");
                setTimeout(function () {
                    setTimeout(function () {
                        $alert.removeClass("alert-msg__extended");
                    }, 10);

                    setTimeout(function () {
                        $alert.removeClass("alert-msg__active");
                    }, 500);

                    setTimeout(function () {
                        $alert.trigger("fancyAlertClosed");
                        $alert.remove();
                    }, 700);
                }, delay);
            },
        };
    }

    showToast(userId, msg) {
        if (userId == undefined) return;
        if (this.queue.length === MAX_PENDING_TOASTS) {
            const oldestRoutine = this.queue.findIndex(toast => toast.userId !== "error");
            if (oldestRoutine < 0 && userId !== "error") return;
            this.queue.splice(Math.max(0, oldestRoutine), 1);
        }
        this.queue.push({ userId, msg });
        if (!this.isShowing) {
            this.processQueue();
        }
    }

    processQueue() {
        if (this.queue.length === 0 || this.isShowing) {
            return;
        }
        this.isShowing = true;
        const { userId, msg } = this.queue.shift();

        let avatarUrl;
        let type;
        if (["info", "error", "success"].includes(userId)) {
            avatarUrl = `/static/img/${userId}.png`;
            type = userId;
        } else {
            avatarUrl = this.player.users[userId]?.avatarUrl || '/static/img/notFound.png';
            type = "success";
        }

        this.fancyAlerts.show({
            type: type,
            msg: msg,
            avatarUrl: avatarUrl,
            timeout: this.queue.length == 0 ? 5000 : 2000,
            onClose: () => {
                this.isShowing = false;
                this.processQueue();
            },
        });
    }
}

class Track {
    constructor(object, requester) {
        this.title = object.title;
        this.author = object.author;
        this.source = object.sourceName ?? object.source;
        this.identifier = object.identifier;
        this.artistArtworkUrl = object.artistArtworkUrl;
        this.artistUrl = object.artistUrl;
        if (object.artworkUrl == undefined) {
            if (this.source === "youtube" && /^[\w-]{11}$/.test(this.identifier)) {
                this.artworkUrl = `https://img.youtube.com/vi/${this.identifier}/hqdefault.jpg`;
            } else {
                this.artworkUrl = "/static/img/notFound.png";
            }
        } else {
            this.artworkUrl = object.artworkUrl;
        }
        this.isStream = object.isStream;
        this.length = Number(object.length);
        this.position = Number(object.position ?? 0);
        this.trackId = object.trackId;
        this.uri = object.uri;
        this.requester = requester;
    }
}

// Queue bounds set by /play live outside the encoded Lavalink track.
function decodeQueueTrack(id, requester, bounds) {
    const track = decode(id, requester);
    if (bounds?.isSeekable === false) track.isSeekable = false;
    if (bounds?.startMs > 0) track.startMs = bounds.startMs;
    if (bounds?.endMs > 0) track.endMs = bounds.endMs;
    return track;
}

function playableRadioStations(stations) {
    return Array.isArray(stations) ? stations.filter(station =>
        typeof station?.name === "string" && typeof station.trackId === "string" && station.trackId.length > 0) : [];
}

class Bot {
    constructor(params) {
        this.avatar = params.botAvatar;
        this.name = params.botName;
        this.id = params.botId.toString();
        this.radioStations = playableRadioStations(params.radioStations);
    }
}

class CurrentArtistPortrait {
    constructor(player, container) {
        this.player = player;
        this.container = container;
        this.lookups = new Map();
        this.image = null;
    }

    spotifyIdentifier() {
        const track = this.player.currentTrack;
        if (track?.source === "spotify" && /^[A-Za-z0-9]{22}$/.test(track.identifier)) {
            return track.identifier;
        }
        return null;
    }

    static validUrl(value) {
        return typeof value === "string" && /^https:\/\/i\.scdn\.co\/image\/[A-Za-z0-9]+$/.test(value);
    }

    receive(tracks) {
        if (!Array.isArray(tracks) || tracks.length !== 1) return;
        let track;
        try {
            track = decode(tracks[0]);
        } catch {
            return;
        }
        if (track.source !== "spotify" || !this.lookups.has(track.identifier) ||
            !CurrentArtistPortrait.validUrl(track.artistArtworkUrl)) return;

        this.lookups.set(track.identifier, track.artistArtworkUrl);
        if (track.identifier === this.spotifyIdentifier()) this.update();
    }

    update() {
        const identifier = this.spotifyIdentifier();
        if (identifier !== this.currentIdentifier) {
            if (this.lookups.get(this.currentIdentifier) === null) this.lookups.delete(this.currentIdentifier);
            this.currentIdentifier = identifier;
        }
        const supplied = this.player.currentTrack?.artistArtworkUrl;
        const url = CurrentArtistPortrait.validUrl(supplied) ? supplied : this.lookups.get(identifier);
        if (!identifier || !url) {
            this.clear();
            if (identifier && !this.lookups.has(identifier) && this.player.selectedBot) {
                if (this.lookups.size >= 64) this.lookups.delete(this.lookups.keys().next().value);
                this.lookups.set(identifier, null);
                this.player.send({ op: "getTracks", callback: "current-artist",
                    query: `https://open.spotify.com/track/${identifier}`, source: "spotify" });
            }
            return;
        }

        if (this.image?.src === url && this.identifier === identifier) return;
        this.clear();
        const image = new Image();
        this.image = image;
        this.identifier = identifier;
        image.alt = "";
        image.referrerPolicy = "no-referrer";
        image.onload = () => {
            if (this.image !== image || this.spotifyIdentifier() !== identifier) return;
            this.container.replaceChildren(image);
            this.container.hidden = false;
        };
        image.onerror = () => {
            if (this.image !== image) return;
            this.container.replaceChildren();
            this.container.hidden = true;
        };
        image.src = url;
    }

    clear() {
        if (!this.image) return;
        this.image = null;
        this.container.replaceChildren();
        this.container.hidden = true;
    }
}

function normalizedRadioSong(song) {
    if (!song || ![song.stationId, song.station, song.artist, song.title].every(value =>
        typeof value === "string" && value.trim())) return null;
    return { stationId: song.stationId, station: song.station.trim(), artist: song.artist.trim(), title: song.title.trim() };
}

function updateRadioPlayback(player, data, playbackId) {
    player.radioPlaybackId = typeof playbackId === "string" && playbackId ? playbackId : null;
    player.radioTrackId = player.radioPlaybackId ? player.currentTrack?.trackId : null;
    player.radioStationId = undefined;
    if (Object.hasOwn(data, "radioStationId")) {
        player.radioStationId = player.radioPlaybackId && typeof data.radioStationId === "string" ? data.radioStationId : null;
    }
    updateRadioMetadata(player, data);
}

function updateRadioMetadata(player, data) {
    player.radioNow = player.radioPlaybackId ? normalizedRadioSong(data.radioNow) : null;
    const ref = data.radioError;
    player.radioError = player.radioPlaybackId && typeof ref === "string" && ref.length === 32 && /^[a-f0-9]+$/.test(ref) ? ref : null;
    if (Array.isArray(data.radioRecent)) {
        player.radioRecent = data.radioRecent.map(normalizedRadioSong).filter(Boolean).slice(0, 12);
    }
}

const methods = {
    closeConnection: function (player, data) {
        updateWarningBar(true);
        player.botIssue = null;
        $("#bot-not-found h3").text(localeTexts.search.connecting);
        $("#bot-not-found .message p, #bot-not-found code").text("");
        $("#bot-not-found a").prop("hidden", true);
        changePage("bot-not-found");
        player.updateSelectedBot(null);
    },

    rateLimited: function (player, data) {
        player.tm.showToast("error", ipcRateLimitMessage(data.reference));
    },

    botNotFound: function (player, data) {
        changePage("bot-not-found");
    },

    botUnavailable: function (player, data) {
        if (player.selectedBot) return;
        const messages = localeTexts.connection;
        const code = /^IPC_[A-Z_]+$/.test(data.code) && Object.hasOwn(messages, data.code)
            ? data.code : "IPC_INIT_FAILED";
        const incident = /^[a-f0-9]{32}$/.test(data.reference) ? code + " · " + data.reference : code;
        player.botIssue = messages[code] + " " + incident;
        $("#bot-not-found h3").text(messages.failed);
        $("#bot-not-found .message p").text(messages[code]);
        $("#bot-not-found code").text(incident);
        $("#retry-bot").prop("hidden", false);
        $("#install-bot").prop("hidden", code !== "IPC_GUILD_UNAVAILABLE");
        if (player.search?.waitingForBot) player.search.setMessage(player.botIssue);
        changePage("bot-not-found");
    },

    initBot: function (player, data) {
        const bot = new Bot(data);
        if (!player.bots.has(bot.id)) {
            player.bots.set(bot.id, bot);
        } else if (Array.isArray(data.radioStations)) {
            player.bots.get(bot.id).radioStations = bot.radioStations;
            if (player.selectedBot?.id === bot.id) player.library?.renderRadioStations();
        }
        if (player.selectedBot == null) {
            player.botIssue = null;
            updateWarningBar(false);
            player.updateSelectedBot(bot.id);
            player.library?.loadHistory(true);
            player.search?.resume();
        }
        player.updateSelectedBotView();
    },

    radioConfig: function (player, data) {
        player.radioImport?.receive(data);
    },

    radioStations: function (player, data) {
        if (!player.selectedBot || !Array.isArray(data.radioStations) ||
            (player.guildId != null && data.guildId != null && String(data.guildId) !== String(player.guildId)) ||
            (data.botId != null && String(data.botId) !== player.selectedBot.id)) return;
        player.selectedBot.radioStations = playableRadioStations(data.radioStations);
        player.library?.renderRadioStations();
        player.updateTrackDetails();
    },

    initUser: function (player, data) {
        player.library.receiveHistory(data);
    },

    initPlayer: function (player, data) {
        player.init({ keepDj: player.guildId === data.guildId });
        player.guildId = data.guildId;
        data["users"].forEach((user) => {
            player.addUser(user);
        });
        player.queue.push(
            ...(data.tracks
                .map((track) => {
                    try {
                        return decodeQueueTrack(track?.trackId, player.users[track?.requesterId], track);
                    } catch (error) {
                        console.error(
                            `Failed to decode track id ${track?.trackId}: ${error}`
                        );
                        return null;
                    }
                })
                .filter((track) => track !== null) || [])
        );
        player.isDJ = data?.isDj;
        player.updateCurrentQueuePos(data?.currentQueuePosition);
        updateRadioPlayback(player, data, data.isPlaying === false ? null : data.playbackId);
        player.isPaused = data?.isPaused;
        player.currentPosition = data?.currentPosition;
        if (data.isPlaying) player.library?.remember(player.currentTrack);
        player.repeat = data?.repeatMode;
        player.channelName = data?.channelName;
        player.autoplay = data?.autoplay;
        player.updateVolume(data?.volume);
        player.isDJ
            ? player.volumeBar.removeAttr("disabled")
            : player.volumeBar.attr("disabled", "disabled");
        player.updateChannelMemberView();

        player.availableFilters = data.availableFilters ?? [];
        player.filters = data.filters ?? [];
        player.updateFilterView();

        $("#queue").sortable({
            animation: 150,
            ghostClass: "sortable-ghost",
            chosenClass: "sortable-chosen",
            disabled: !data?.isDj,
            filter: ".queue-row-controls",
            preventOnFilter: false,
            onStart: () => removeContextMenu(),
            onMove: ({ to }) => to.getAttribute("aria-busy") !== "true",

            onEnd: function (evt) {
                let index = evt.oldIndex + 1;
                let newIndex = evt.newIndex + 1;
                if (index != newIndex) {
                    player.send({
                        op: "moveTrack",
                        index: evt.oldIndex + 1,
                        newIndex: evt.newIndex + 1,
                    });
                }
            },
        });
    },

    getRecommendation: function (player, data) {
        player.library.receiveRecommendations(data);
    },

    getLyrics: function (player, data) {
        if (Object.keys(data.lyrics).length === 0) {
            changePage("no-lyrics-found");
        } else {
            const pageId = data.callback;
            if (typeof pageId !== "string" || !pageId.startsWith("lyrics-page-")) return;
            $(document.getElementById(pageId)).replaceWith(buildLyricHtml(pageId, data));
        }
    },

    playerUpdate: function (player, data) {
        player.lastUpdate = data["lastUpdate"];
        player.isConnected = data["isConnected"];
        player.currentPosition = data["lastPosition"];
    },

    trackUpdate: function (player, data) {
        let track = player.updateCurrentQueuePos(data["currentQueuePosition"]);
        updateRadioPlayback(player, data, track && track.trackId === data.trackId ? data.playbackId : null);
        player.isPaused = data["isPaused"];
        player.currentPosition = data.currentPosition ?? 0;
        player.updateTime();
        if (track?.trackId != data["trackId"]) {
            player.send({ op: "initPlayer" });
        } else if (track) {
            player.library?.remember(track);
        }
    },

    radioMetadata: function (player, data) {
        if (!player.guildId || data.guildId !== player.guildId || !player.radioPlaybackId ||
            data.playbackId !== player.radioPlaybackId) return;
        const station = player.currentRadioStation();
        const stationId = Object.hasOwn(data, "radioStationId") ? data.radioStationId : station?.id;
        if (!station || (stationId !== null && stationId !== station.id) ||
            (data.radioNow != null && data.radioNow.stationId !== stationId)) return;
        if (stationId === null) updateRadioPlayback(player, data, null);
        else updateRadioMetadata(player, data);
        player.updateTrackDetails();
    },

    addTrack: function (player, data) {
        let tracks = data.tracks
            .map((trackId, index) => {
                try {
                    return decodeQueueTrack(trackId, player.users[data?.requesterId], data.trackBounds?.[index]);
                } catch (error) {
                    console.error(
                        `Failed to decode track id ${trackId}: ${error}`
                    );
                    return null;
                }
            })
            .filter((track) => track !== null);

        if (data.tracks.length == 1) {
            var msg = formatString(
                localeTexts.addTrack,
                decode(data.tracks[0]).title
            );
        } else {
            var msg = formatString(localeTexts.addMultipleTrack, tracks.length);
        }
        player.tm.showToast(data["requesterId"], msg);

        if (data.position >= 1 && player.isPlaying) {
            player.queue.splice(
                player.currentQueuePosition + data.position,
                0,
                ...tracks
            );
        } else {
            player.queue.push(...tracks);
        }
        player.updateCurrentQueuePos();
        player.search?.selectionAdded(data);
    },

    getTracks: function (player, data) {
        let callback = data?.callback;
        let tracks = data?.tracks;

        if (callback === SEARCH_CALLBACK) return player.search.receive(data);
        if (callback === "poland-top-tracks") return player.library.receiveChart(data);
        if (callback === "current-artist") return player.artistPortrait.receive(tracks);
        if (tracks == undefined || typeof callback !== "string") return;

        const region = $(document.getElementById(callback));

        if (callback.startsWith("playlist-page-")) {
            selectedPlaylistPayload.tracks = tracks;
            region.replaceWith(
                buildPlaylistHtml(
                    callback.replace("playlist-page-", ""),
                    selectedPlaylistPayload,
                    "playlist"
                )
            );
        } else {
            region.empty();

            data.tracks.forEach((trackId) => {
                const track = decode(trackId);

                // Append the new track
                region.append(buildTrackCardHtml(track));
            });
        }
    },

    playerClose: function (player, data) {
        player.init();
    },

    updateGuild: function (player, data) {
        const user = data["user"];
        player.channelName = data["channelName"];

        if (data["isJoined"]) {
            player.addUser(user);
        } else {
            if (player.users.hasOwnProperty(user["userId"])) {
                delete player.users[user["userId"]];
            }
        }
        player.updateChannelMemberView();
    },

    updatePause: function (player, data) {
        player.isPaused = data["pause"];
        player.currentPosition = data.currentPosition ?? player.currentPosition;
        player.tm.showToast(
            data["requesterId"],
            player.isPaused ? localeTexts.paused : localeTexts.resumed
        );
    },

    updatePosition: function (player, data) {
        const position = msToReadableTime(data.position);
        player.tm.showToast(
            data.requesterId,
            formatString(
                data.position >= player.currentPosition
                    ? localeTexts.forward
                    : localeTexts.rewind,
                position
            )
        );
        player.currentPosition = data.position;
        player.updateTime();
    },

    updateVolume: function (player, data) {
        player.updateVolume(data?.volume);
        player.tm.showToast(
            data.requesterId,
            formatString(localeTexts.volume, data?.volume)
        );
    },

    swapTrack: function (player, data) {
        const { index1: firstTrackData, index2: secondTrackData } = data;

        const firstTrackIndex =
            player.currentQueuePosition + firstTrackData.index;
        const secondTrackIndex =
            player.currentQueuePosition + secondTrackData.index;

        const firstTrack = player.queue.at(firstTrackIndex);
        const secondTrack = player.queue.at(secondTrackIndex);

        if (
            firstTrack.trackId != secondTrackData.trackId ||
            secondTrack.trackId != firstTrackData.trackId
        ) {
            return player.send({ op: "initPlayer" });
        }

        [player.queue[firstTrackIndex], player.queue[secondTrackIndex]] = [
            player.queue[secondTrackIndex],
            player.queue[firstTrackIndex],
        ];
        player.tm.showToast(
            data["requesterId"],
            formatString(
                localeTexts.swapTrack,
                firstTrack.title,
                secondTrack.title
            )
        );
        player.updateCurrentQueuePos();
    },

    moveTrack: function (player, data) {
        let movedTrack = data?.movedTrack;
        let newIndex = data?.newIndex;

        let element = player.queue.splice(
            player.currentQueuePosition + movedTrack?.index,
            1
        )[0];
        if (element?.trackId != movedTrack?.trackId) {
            return player.send({ op: "initPlayer" });
        }
        player.queue.splice(player.currentQueuePosition + newIndex, 0, element);
        player.tm.showToast(
            data["requesterId"],
            formatString(localeTexts.moveTrack, element.title, newIndex)
        );
        player.updateCurrentQueuePos();
    },

    shuffleTrack: function (player, data) {
        const tracks = data?.tracks;
        const queueType = data?.queueType;

        if (!tracks) return;

        const decodedTrack = (track) => {
            try {
                return decodeQueueTrack(track?.trackId, player.users[track?.requesterId], track);
            } catch (error) {
                console.error(
                    `Failed to decode track id ${track?.trackId}: ${error}`
                );
                return null;
            }
        };

        if (queueType === "queue") {
            player.queue.splice(player.currentQueuePosition + 1);
            player.queue.push(
                ...tracks.map(decodedTrack).filter((track) => track !== null)
            );
        } else {
            player.queue.splice(
                0,
                player.currentQueuePosition,
                ...tracks.map(decodedTrack).filter((track) => track !== null)
            );
        }

        player.tm.showToast(
            data.requesterId,
            formatString(localeTexts.shuffleTracks, localeTexts.queueLabels[queueType] ?? queueType)
        );
        player.updateCurrentQueuePos();
    },

    repeatTrack: function (player, data) {
        player.repeat = data.repeatMode;
        player.tm.showToast(
            data["requesterId"],
            formatString(localeTexts.repeatTrack, localeTexts.repeatModes[data.repeatMode] ?? data.repeatMode)
        );
    },

    removeTrack: function (player, data) {
        const indexes = data.indexes;
        if (!Array.isArray(indexes) || !indexes.length || indexes.some((index, i) =>
            !Number.isInteger(index) || index < 0 || index >= player.queue.length ||
            (i > 0 && index <= indexes[i - 1])) || player.queue[indexes[0]]?.trackId !== data.firstTrackId) {
            return player.send({ op: "initPlayer" });
        }
        const firstTrackTitle = player.queue[indexes[0]].title;

        for (let i = indexes.length - 1; i >= 0; i--) {
            player.queue.splice(indexes[i], 1);
        }

        if (indexes.length == 1) {
            var msg = formatString(
                localeTexts.removeTrack,
                firstTrackTitle
            );
        } else {
            var msg = formatString(localeTexts.removeMultiple, indexes.length);
        }
        player.tm.showToast(data["requesterId"], msg);
        player.updateCurrentQueuePos();
    },

    clearQueue: function (player, data) {
        let queueType = data?.queueType;
        if (queueType === "queue") {
            // Clear all tracks after the current position
            player.queue.splice(
                player.currentQueuePosition + 1,
                player.queue.length - (player.currentQueuePosition + 1)
            );
        } else if (queueType === "history") {
            // Ensure current position is valid and clear history
            if (player.currentQueuePosition > 0) {
                player.queue.splice(0, player.currentQueuePosition);
                player.currentQueuePosition = 0;
            }
        }

        player.tm.showToast(
            data["requesterId"],
            formatString(localeTexts.clearQueue, localeTexts.queueLabels[data.queueType] ?? data.queueType)
        );
        player.updateCurrentQueuePos();
    },

    toggleAutoplay: function (player, data) {
        player.autoplay = data.status;
        player.tm.showToast(
            data["requesterId"],
            formatString(
                localeTexts.autoplay,
                player.autoplay ? localeTexts.enabled : localeTexts.disabled
            )
        );
    },

    loadPlaylist: function (player, data) {
        var playlist = player.playlists[data.playlistId];
        if (!playlist) return;
        if (Number.isSafeInteger(data.syncedAt)) {
            if (playlist.syncedAt > data.syncedAt) return;
            playlist.syncedAt = data.syncedAt;
        }
        if (isSpotifyOnlinePlaylist(playlist)) {
            for (const key of ["spotifyOwnerName", "spotifyOwnerUrl", "importedByName"]) {
                if (typeof data[key] === "string") playlist[key] = data[key];
            }
        }
        playlist.tracksVersion = typeof data.tracksVersion === "string" && PLAYLIST_TRACK_VERSION.test(data.tracksVersion)
            ? data.tracksVersion : undefined;
        playlist.tracks = data.tracks;
        replaceUserPlaylistPage(data.playlistId, playlist);
    },

    updatePlaylist: function (player, data) {
        let status = data.status;

        if (["spotifyPreview", "spotifyImported", "spotifySynced", "spotifyError"].includes(status)) {
            if (status === "spotifyError" && data.requestId == null) {
                const message = spotifyErrorText(data.code, data.reference);
                const field = $('.modal-background[data-id="createPlaylist"] .section[data-id="playlistUrl"]');
                const playlistId = String(data.playlistId ?? "");
                if (SPOTIFY_PLAYLIST_ID.test(playlistId)) {
                    const page = document.getElementById(`playlist-page-${playlistId}`);
                    page?.querySelector(".playlist-loading")?.remove();
                    const notice = page?.querySelector(".playlist-operation-status");
                    if (notice) {
                        notice.textContent = message;
                        notice.hidden = false;
                    } else {
                        player.tm.showToast("error", message);
                    }
                } else if (data.playlistId == null && field.is(":visible")) {
                    field.addClass("error").find(".error-msg").text(message);
                } else {
                    player.tm.showToast("error", message);
                }
            } else {
                player.search.spotify.receive(data);
            }
            return;
        }

        if (status == "created") {
            player.playlists[data.playlistId] = data.data;
            player.updatePlaylistSelector();
            player.tm.showToast("success", data.msg);
            closeAllModals();
        } else if (status == "deleted") {
            delete player.playlists[data.playlistId];
            player.updatePlaylistSelector();
            backToLastPage();
            player.tm.showToast("success", data.msg);
            closeAllModals();
        } else if (status == "renamed") {
            player.playlists[data.playlistId].name = data.name;
            player.updatePlaylistSelector();
            player.tm.showToast("success", data.msg);
            closeAllModals();
        } else if (status == "error") {
            let $errorSection = $(
                `.modal-container .section[data-id="${data.field}"]`
            );
            $errorSection.addClass("error");
            $errorSection.find(".error-msg").text(data.msg);
        } else if (status == "addTrack") {
            if (data.playlistId in player.playlists) {
                player.playlists[data.playlistId]?.tracks.push(data.trackId);
                player.tm.showToast("success", data.msg);
            }
        } else if (status == "removeTrack") {
            if (data.playlistId in player.playlists) {
                let trackId =
                    player.playlists[data.playlistId]?.tracks[
                    data.trackPosition
                    ];
                if (trackId != data.trackId) return;

                player.playlists[data.playlistId]?.tracks.splice(
                    data.trackPosition,
                    1
                );
                $(`#playlist-page-${data.playlistId}`).replaceWith(
                    buildPlaylistHtml(
                        data.playlistId,
                        player.playlists[data.playlistId],
                        "user-playlist"
                    )
                );
                player.tm.showToast("success", data.msg);
            }
        } else if (status == "updateInbox") {
            if (data?.accept) {
                player.playlists[data.playlistId] = data.data;
                player.updatePlaylistSelector();
                player.tm.showToast("success", data.msg);
            }

            player.inboxes = player.inboxes.filter(
                (mail) =>
                    mail.sender.id !== data.senderId &&
                    mail.referId !== data.referId
            );
            player.updateInboxList();
        }

        player.updateCurrentQueuePos();
    },

    getMutualGuilds: function (player, data) {
        const $settingsPage = $("#settings-page");

        const createServerCard = (serverId, serverData, isInvite = false) => {
            return `
                <div class="server-card ${isInvite ? "" : "access-server-settings"
                }" data-id="${escapeHtml(serverId)}">
                    <div class="banner">
                        <img src="${escapeHtml(imageUrl(serverData.banner, "/static/img/default-banner.svg"))}" data-fallback="/static/img/default-banner.svg" alt="">
                    </div>
                    <div class="info">
                        <img class="server-icon" src="${escapeHtml(imageUrl(serverData.avatar))}" alt="">
                        <div class="server-info">
                            <p class="title">${escapeHtml(serverData.name)}</p>
                            <p class="description">${isInvite
                    ? localeTexts.settings.variable.inviteText
                    : serverData.memberCount == null ? "" : `${escapeHtml(serverData.memberCount)}&nbsp;${localeTexts.settings.variable.membersText}`
                }</p>
                        </div>
                    </div>
                    <div class="action-info">
                        <span class="material-symbols-outlined">${isInvite ? "add" : "construction"
                }</span>
                    </div>
                </div>`;
        };

        let html = "";

        if (player.guildId !== null && data.mutualGuilds[player.guildId]) {
            const serverData = data.mutualGuilds[player.guildId];
            html += `
                <div class="section">
                    <div class="header">
                        <div class="sub-title">
                            <h2>${localeTexts.settings.variable.header1}</h2>
                        </div>
                    </div>
                    <div class="server-cards">
                        ${createServerCard(player.guildId, serverData)}
                    </div>
                </div>`;
        }

        // My Servers Section
        html += `
            <div class="section">
                <div class="header">
                    <div class="sub-title">
                        <p>${localeTexts.settings.variable.description2}</p>
                        <h2>${localeTexts.settings.variable.header2}</h2>
                    </div>
                </div>
                <div class="server-cards">
                    ${Object.entries(data.mutualGuilds)
                .map(([serverId, serverData]) => {
                    if (player.guildId && player.guildId === serverId)
                        return "";
                    return createServerCard(serverId, serverData);
                })
                .join("")}
                </div>
            </div>`;

        // The configured server is already installed in normal operation.
        if (Object.keys(data.inviteGuilds).length && document.getElementById("install-bot")) html += `
            <div class="section">
                <div class="header">
                    <div class="sub-title">
                        <p>${localeTexts.settings.variable.description3}</p>
                        <h2>${localeTexts.settings.variable.header3}</h2>
                    </div>
                </div>
                <div class="server-cards">
                    ${Object.entries(data.inviteGuilds)
                .map(
                    ([serverId, serverData]) => `
                        <a href="${escapeHtml(document.getElementById("install-bot").href)}" target="_blank" rel="noopener noreferrer">
                            ${createServerCard(serverId, serverData, true)}
                        </a>
                    `
                )
                .join("")}
                </div>
            </div>`;

        if (player.radioImport) html += buildRadioSettingsShortcut();
        html += getFooterHtml();
        $settingsPage.html(html);
    },

    getSettings: function (player, data) {
        player.currentSettings = data;
        $(`#server-page-${data.guild.id}`).replaceWith(
            buildSettingPageHtml(data.guild.id, {
                guild: data.guild,
                radioSettings: !!player.radioImport,
                fields: {
                    prefix: {
                        title: localeTexts.settings.prefix.title,
                        description: localeTexts.settings.prefix.description,
                        placeholder: "?",
                        default: data.settings.prefix,
                        inputType: "text",
                        maxLength: 3,
                        optionClasses: [],
                    },
                    lang: {
                        title: localeTexts.settings.language.title,
                        description: localeTexts.settings.language.description,
                        default: data.settings.lang,
                        options: data.options.languages,
                        inputType: "dropdown",
                        optionClasses: [],
                    },
                    queue_type: {
                        title: localeTexts.settings.queueType.title,
                        description: localeTexts.settings.queueType.description,
                        default: data.settings.queueType,
                        options: data.options.queueModes,
                        inputType: "dropdown",
                        optionClasses: [],
                    },
                    dj: {
                        title: localeTexts.settings.dj.title,
                        description: localeTexts.settings.dj.description,
                        default: data.settings.dj,
                        options: data.options.roles,
                        inputType: "dropdown",
                        optionClasses: [],
                    },
                    "24/7": {
                        title: localeTexts.settings._247.title,
                        description: localeTexts.settings._247.description,
                        default: data.settings["24/7"],
                        inputType: "switch",
                        optionClasses: [],
                    },
                    disabled_vote: {
                        title: localeTexts.settings.voteDisable.title,
                        description:
                            localeTexts.settings.voteDisable.description,
                        default: data.settings?.disabled_vote,
                        inputType: "switch",
                        optionClasses: [],
                    },
                    controller_msg: {
                        title: localeTexts.settings.controllerMsg.title,
                        description:
                            localeTexts.settings.controllerMsg.description,
                        default: data.settings?.controller_msg,
                        inputType: "switch",
                        optionClasses: [],
                    },
                    duplicate_track: {
                        title: localeTexts.settings.duplicateTrack.title,
                        description:
                            localeTexts.settings.duplicateTrack.description,
                        default: data.settings?.duplicate_track,
                        inputType: "switch",
                        optionClasses: [],
                    },
                    silent_msg: {
                        title: localeTexts.settings.silentMsg.title,
                        description: localeTexts.settings.silentMsg.description,
                        default: data.settings?.silent_msg,
                        inputType: "switch",
                        optionClasses: [],
                    },
                    stage_announce_template: {
                        title: localeTexts.settings.stageAnnounceTemplate.title,
                        description:
                            localeTexts.settings.stageAnnounceTemplate
                                .description,
                        default: data.settings.stage_announce_template,
                        inputType: "text",
                        optionClasses: ["long-input"],
                    },
                },
            })
        );
    },

    updateFilter: function (player, data) {
        if (Array.isArray(data.filters)) {
            player.filters = data.filters;
            const tag = data.filter?.tag;
            if (data.type === "reset" || data.type === "resetEffects") {
                player.tm.showToast(data.requesterId, localeTexts.effects.reset);
            } else if (tag && ["add", "remove"].includes(data.type)) {
                player.tm.showToast(data.requesterId, formatString(localeTexts.effects[data.type], tag));
            }
            return player.updateFilterView();
        }
        if (data?.type === "reset") {
            player.filters = [];
            player.tm.showToast(data["requesterId"], localeTexts.effects.reset);
        } else if (data.filter) {
            let index = player.filters.findIndex(
                (filter) => filter.tag === data.filter.tag
            );
            if (data?.type === "add") {
                if (index !== -1) {
                    player.filters[index] = data.filter;
                } else {
                    player.filters.push(data.filter);
                }
                player.tm.showToast(
                    data["requesterId"],
                    formatString(localeTexts.effects.add, data.filter.tag)
                );
            } else if (data?.type == "remove") {
                if (index !== -1) {
                    player.filters.splice(index, 1);
                    player.tm.showToast(
                        data["requesterId"],
                        formatString(
                            localeTexts.effects.remove,
                            data.filter.tag
                        )
                    );
                }
            }
        }

        player.updateFilterView();
    },

    getFeaturedPlaylists: function (player, data) {
        const region = $(`#${data.callback}`);
        region.empty();

        data.playlists.forEach((playlist) => {
            // Append the new playlist
            region.append(buildPlaylistCardHtml(playlist));
        });
    },

    getCategoryPlaylists: function (player, data) {
        const region = $(`#${data.callback}`);
        region.empty();

        data.playlists.forEach((playlist) => {
            // Append the new playlist
            region.append(buildPlaylistCardHtml(playlist));
        });
    },

    errorMsg: function (player, data) {
        if (data.code === "IPC_QUEUE_REMOVE_CHANGED") {
            player.send({ op: "initPlayer" });
            const incident = errorReference(data.code, data.reference);
            return player.tm.showToast("error", `${localeTexts.queueRemoveChanged} (${incident})`);
        }
        player.tm.showToast(data["level"], data["msg"]);
    },
};

class Player {
    constructor() {
        this.socket = new Socket(
            this,
            `${window.location.protocol === "https:" ? "wss" : "ws"}://${window.location.host}/ws_user`
        );
        this.socket.connect(this);
        this.socket.addMessageListener((msg) => this.handleMessage(msg));
        this.tm = new ToastManager(this);
        this.timer = new Timer(() => this.updateTime(1000), 1000);
        this.userId = null;
        this.isDJ = false;
        this.date = new Date();
        this.queue = [];

        this.guildId = null;
        this.users = {};
        this.searchList = [];
        this.repeat = "off";
        this.currentTrack = null;
        this.currentQueuePosition = 0;
        this.currentPosition = 0;
        this.isPaused = false;
        this.volume = 100;
        this.lastUpdate = 0;
        this.isConnected = true;
        this.autoplay = false;

        this.bots = new Map();
        this.selectedBot = null;

        this.channelName = "";
        this.playlists = [];
        this.inboxes = [];

        this.currentSettings = {};
        this.modifySettings = {};

        this.filters = [];
        this.availableFilters = [];

        this.positionBar = $("#position-bar");
        this.volumeBar = $("#volume-bar");
        this.volumeValue = document.getElementById("volume-value");
        this.volumeBar.on("input", () => this.updateVolume(this.volumeBar.val()));
        this.volumeBar.on("change", () => this.send({ op: "updateVolume", volume: this.volumeBar.val() }));
        this.likeBtn = $("#like-btn");
        this.startTime = $("#start-time");
        this.artistPortrait = new CurrentArtistPortrait(this, document.getElementById("now-playing-artist-portrait"));

        this.updateFilterView();
    }

    handleMessage(msg) {
        const data = JSON.parse(msg);
        const op = data.op;
        if (op === "updateFilter" && data.type === "transitionClock") {
            if (data.guildId === this.guildId) this.dj?.receiveClock(data);
            return;
        }
        if (op === "radioMetadata") return methods.radioMetadata(this, data);
        if (op === "radioConfig") return methods.radioConfig(this, data);
        if (op === "radioStations") return methods.radioStations(this, data);
        if (op === "trackUpdate" && data.guildId && data.guildId !== this.guildId) return;
        const validMethods = Object.keys(methods);

        if (validMethods.includes(op)) {
            methods[op](this, data);
            if (["initPlayer", "trackUpdate", "updateFilter", "updatePosition", "errorMsg"].includes(op)) this.dj?.receive(data);
            else this.dj?.render();
        } else {
            console.log(`Invalid action: ${op}`);
        }

        this.artistPortrait.update();
        return this.updateInfo();
    }

    init({ keepDj = false } = {}) {
        this.isDJ = false;
        this.volumeBar.attr("disabled", "disabled");
        this.updateVolume(null);
        this.date = new Date();
        this.queue = [];

        this.guildId = null;
        this.users = {};
        this.repeat = "off";
        this.currentTrack = null;
        updateRadioPlayback(this, { radioRecent: [] }, null);
        this.currentQueuePosition = 0;
        this.currentPosition = 0;
        this.isPaused = false;
        this.volume = 100;
        this.lastUpdate = 0;
        this.isConnected = true;
        this.autoplay = false;
        this.channelName = "";
        this.filters = [];
        if (!keepDj) this.dj?.reset();

        this.updateCurrentQueuePos();
        this.updateSelectedBotView();
        this.updateChannelMemberView();
        this.updateFilterView();
        this.updateInfo();
    }

    addUser(user) {
        this.users[user["userId"]] = { ...user };
    }

    togglePause() {
        this.send({ op: "updatePause", pause: !this.isPaused });
    }

    skipTo(index = 1) {
        this.send({ op: "skipTo", index: index });
    }

    backTo(index = 1) {
        this.send({ op: "backTo", index: index });
    }

    seekTo(tempPosition, playbackId) {
        const message = { op: "updatePosition", position: Math.trunc(tempPosition) };
        if (playbackId) message.playbackId = playbackId;
        this.send(message);
    }

    shuffle() {
        if (this.queue.length - this.currentQueuePosition > 3) {
            this.send({ op: "shuffleTrack" });
        } else {
            this.tm.showToast(
                "info",
                localeTexts.errors.noEnoughTrackToShuffle
            );
        }
    }

    repeatMode() {
        this.send({ op: "repeatTrack" });
    }

    send(payload) {
        this.socket.send(payload);
    }

    isPlaying() {
        return this.currentTrack != undefined && this.isConnected;
    }

    updateSelectedBot(botId) {
        const previousBot = this.selectedBot;
        const previousStation = this.currentRadioStation();
        if (botId == null) {
            this.bots.clear();
            $(".bot-selection .selected .left").html(`<p></p>`);
            this.selectedBot = null;
        } else {
            var botId = botId.toString();
            var bot = this.bots.get(botId);
            if (bot != undefined) {
                $(".bot-selection .selected .left").html(
                    `<img src="${escapeHtml(imageUrl(bot.avatar, "/static/img/notFound.png"))}" alt=""><p>${escapeHtml(bot.name)}</p>`
                );
                this.send({ op: "updateSelectedBot", botId: botId });
                if (this.selectedBot?.id !== bot.id) this.dj?.reset();
                this.selectedBot = bot;
            } else {
                this.tm.showToast("error", localeTexts.errors.selectBotError);
            }
        }
        if (previousBot !== this.selectedBot && (previousStation || this.radioPlaybackId || this.radioRecent?.length)) {
            updateRadioPlayback(this, { radioStationId: null, radioRecent: [] }, null);
            this.updateTrackDetails();
        }
        this.updateSelectedBotView();
        this.search?.connectionChanged();
        this.library?.renderRadioStations();
        this.radioImport?.connectionChanged();
    }

    updateSelectedBotView() {
        const $view = $(".bot-selection .options");
        $view.empty();
        const canSwitch = this.selectedBot !== null && this.bots.size > 1;
        $(".bot-selection .bot-toggle").prop("hidden", !canSwitch);
        if (!canSwitch) {
            this.setBotOptionsExpanded(false);
            return;
        }

        this.bots.forEach((value) => {
            if (value !== this.selectedBot) {
                $view.append(
                    `<button type="button" class="option" data-id="${escapeHtml(value.id)}">
                        <img src="${escapeHtml(imageUrl(value.avatar, "/static/img/notFound.png"))}" alt="">
                        <span class="bot-option-name">${escapeHtml(value.name)}</span>
                    </button>`
                );
            }
        });
    }

    setBotOptionsExpanded(expanded) {
        const $toggle = $(".bot-selection .bot-toggle");
        const isExpanded = expanded && !$toggle.prop("hidden");
        $toggle.attr("aria-expanded", String(isExpanded));
        $(".bot-selection .options").prop("hidden", !isExpanded);
    }

    updateFilterView() {
        const filterView = $("#effect-panel");
        const isEnabled = this.filters.length != 0;

        let options = `
            <div class="option ${isEnabled ? "" : "active"}" data-id="none">
                <span class="material-symbols-outlined">block</span>
                <p>${localeTexts.effects.tags.none}</p>
            </div>
        `;

        this.availableFilters.forEach((element) => {
            const isActive = this.filters.some(
                (filter) => filter.tag === element.tag
            );
            const { icon = "help", text = localeTexts.effects.unknown } =
                EFFECT_ICONS[element.tag] || {};

            options += `
                <div class="option ${isActive ? "active" : ""}" data-id="${escapeHtml(element.tag)}">
                    <span class="material-symbols-outlined">${icon}</span>
                    <p>${capitalize(text)}</p>
                </div>`;
        });

        filterView.html(`
            <div class="section" style="position: sticky;">
                <div class="info">
                    <h4>${localeTexts.effects.header}</h4>
                    <p>${localeTexts.effects.description}</p>
                </div>
            </div>

            <div class="options">${options}</div>
            <div class="control"></div>
        `);
    }

    updatePlaylistSelector() {
        let playlistSelector = $("#playlist-selector");
        playlistSelector.empty();
        Object.entries(this.playlists).forEach(([key, value]) => {
            const importer = isSpotifyOnlinePlaylist(value) ? spotifyPlaylistImporter(value) : "";
            playlistSelector.append(
                `<div class="menu-btn no-icon${importer ? " has-playlist-importer" : ""}" id="menu-playlist-page-${escapeHtml(key)}" data-id="${escapeHtml(key)}">
                    <p>${escapeHtml(value.name)}</p>
                    ${importer ? `<p class="playlist-menu-importer" title="${escapeHtml(localeTexts.spotifyImport.importedBy)} · ${escapeHtml(importer)}">Import · ${escapeHtml(importer)}</p>` : ""}
                </div>`
            );
        });
    }

    updateCurrentQueuePos(pos) {
        const togglePlayNextSection = () => {
            const $playNextSection = $("#play-next-section");
            const shouldShow =
                this.queue.length - 1 > this.currentQueuePosition &&
                !$("#history-section").is(":visible");
            shouldShow ? $playNextSection.fadeIn() : $playNextSection.fadeOut();
        };

        if (pos !== undefined) {
            this.currentQueuePosition = pos - 1;
        }

        this.currentTrack = this.queue[this.currentQueuePosition];
        const $historySection = $("#history-section");
        const $nowPlayingSection = $("#now-playing-section");

        // Show or hide now playing section
        this.currentTrack
            ? $nowPlayingSection.fadeIn()
            : $nowPlayingSection.fadeOut();

        // Handle history section visibility
        if (this.currentQueuePosition < 1) {
            $historySection.fadeOut(200, () => {
                togglePlayNextSection();
            });
        } else {
            togglePlayNextSection();
        }

        // Update like button and position bar
        const isTrackInPlaylist = this.playlists?.["200"]?.["tracks"]?.includes(
            this.currentTrack?.trackId
        );
        this.likeBtn.toggleClass("filled", isTrackInPlaylist);
        this.positionBar.attr(
            "disabled",
            this.currentTrack?.isStream ? "disabled" : false
        );

        this.updateImage("#controller-img", this.currentTrack?.artworkUrl);
        this.updateImage("#now-playing-img", this.currentTrack?.artworkUrl);
        this.updateImage(
            "#now-playing-requester-img",
            this.currentTrack?.requester?.avatarUrl || '/static/img/notFound.png'
        );

        this.updateSpotifyArtworkColor();
        this.updateQueueList();
        return this.currentTrack;
    }

    updateSpotifyArtworkColor() {
        const grid = $(".main-grid-container");
        grid.css("box-shadow", "");
        this.spotifyColorImage = null;
        const track = this.currentTrack;
        if (track?.source !== "spotify") return;
        const src = imageUrl(track.artworkUrl);
        if (!src || src === "/static/img/notFound.png") return;

        const image = new Image();
        this.spotifyColorImage = image;
        image.crossOrigin = "anonymous";
        image.referrerPolicy = "no-referrer";
        image.onload = () => {
            if (this.spotifyColorImage !== image || this.currentTrack !== track || !image.naturalWidth || !image.naturalHeight) return;
            let color;
            try {
                color = new ColorThief().getColor(image);
            } catch {
                return;
            }
            if (!Array.isArray(color) || color.length !== 3 ||
                color.some(channel => !Number.isInteger(channel) || channel < 0 || channel > 255)) return;

            if (preferences.getItem("theme") !== "light" && !isDarkColor(color)) {
                color = darkenColor(color, 0.3);
            }
            grid.css("box-shadow", `inset 0 -90px 30px rgba(${color.join(",")}, 0.6)`);
        };
        image.src = src;
    }

    updateInboxList() {
        const $inboxPanel = $("#inbox-panel .sections");
        $("#toggle-inbox-panel .btn").toggleClass(
            "active",
            this.inboxes.length > 0
        );
        $inboxPanel.empty();
        this.inboxes.forEach((mail) => {
            if (mail?.type !== "invite") return;

            let date = new Date(mail?.time * 1000);

            $inboxPanel.append(`
                <div class="message" data-id="${escapeHtml(mail?.sender?.id)}-${escapeHtml(mail?.referId)}">
                    <div>
                        <img src="${escapeHtml(imageUrl(mail?.sender?.avatarUrl, "/static/img/notFound.png"))}"
                            alt="">
                    </div>
                    <div>
                        <p class="title">${escapeHtml(mail.title)}</p>
                        <p class="time">${date.toDateString()} • ${date.toLocaleTimeString()}</p>
                        <p class="description">${escapeHtml(mail.description).replace(
                    "\n",
                    "<br>"
                )}</p>
                        <div class="actions">
                            <p class="action accept">${localeTexts.accept}</p>
                            <p class="action">${localeTexts.cancel}</p>
                        </div>
                    </div>
                </div>`);
        });

        if (!this.inboxes.length) {
            $inboxPanel.append(`
                <div class="no-message">
                    <img src="/static/img/noMessage.svg" alt="">
                    <p>${localeTexts.errors.noInboxMessage}</p>
                </div>`);
        }
    }

    updateQueueList() {
        const queue = document.getElementById("queue");
        const focusedTrack = document.activeElement?.closest("#queue .track");
        const focusIndex = focusedTrack ? Array.prototype.indexOf.call(queue.children, focusedTrack) : -1;
        removeContextMenu();
        $("#queue").removeAttr("aria-busy").html(
            this.queue
                .slice(this.currentQueuePosition + 1)
                .map((track) => buildQueueTrackHtml(track, { upcoming: true, canRemove: this.isDJ }))
                .join("")
        );
        if (focusIndex >= 0) {
            const row = queue.children[Math.min(focusIndex, queue.children.length - 1)];
            (row?.querySelector(".queue-track-more") ?? queue).focus({ preventScroll: true });
        }

        $("#history-queue").html(
            this.queue
                .slice(0, this.currentQueuePosition)
                .reverse()
                .map((track) => buildQueueTrackHtml(track))
                .join("")
        );
    }

    updateTime(elapsedMs = 0) {
        const trackLength = this.currentTrack?.length ?? 0;

        if (this.currentTrack?.isStream) {
            this.startTime.text("∞");
            this.updateBar(this.positionBar, 500, 100);
            return this.timer.stop();
        }

        if (!trackLength) {
            this.startTime.text("00:00");
            this.updateBar(this.positionBar, 0, 0);
            return this.timer.stop();
        }

        if (!this.isPaused) {
            this.currentPosition = Math.min(trackLength, this.currentPosition + elapsedMs * (this.dj?.mixer.speed ?? 1));
        }
        this.startTime.text(msToReadableTime(this.currentPosition));

        const time = (this.currentPosition / trackLength) * 500;
        const progress = (time / this.positionBar.attr("max")) * 100;

        this.updateBar(this.positionBar, time, progress);
        this.dj?.renderPosition();
    }

    updateVolume(value) {
        const volume = value == null ? NaN : Number(value);
        const isKnown = Number.isInteger(volume) && volume >= 0;
        const barVolume = isKnown ? Math.min(volume, 100) : 0;
        const percent = isKnown ? `${volume}%` : "—";
        this.updateBar(this.volumeBar, barVolume, barVolume);
        this.volumeValue.textContent = percent;
        if (isKnown) {
            this.volumeBar.attr("aria-valuetext", percent);
        } else {
            this.volumeBar.removeAttr("aria-valuetext");
        }
    }

    updateBar(bar, time, progress) {
        bar.val(time);
        bar.css(
            "background",
            `linear-gradient(to right, var(--primary) ${progress}%, var(--text-muted) ${progress}%)`
        );
    }

    currentRadioStation() {
        if (this.currentTrack?.source !== "http" || !this.currentTrack.isStream) return null;
        if (this.radioPlaybackId && this.radioTrackId !== this.currentTrack.trackId) return null;
        const stations = this.selectedBot?.radioStations ?? [];
        if (this.radioStationId !== undefined) {
            return stations.find(station => station.id === this.radioStationId) ?? null;
        }
        return stations.find(station => station.trackId === this.currentTrack.trackId) ?? null;
    }

    updateTrackDetails() {
        const currentTrack = this.currentTrack;
        const station = this.currentRadioStation();
        const song = station && this.radioNow?.stationId === station.id ? this.radioNow : null;
        const error = station && this.radioError;
        const title = song?.title ?? station?.name ?? currentTrack?.title ?? "";
        const artist = song?.artist ?? (station ? "" : currentTrack?.author ?? "");
        const link = song ? radioSongLink(song) : originalTrackLink(currentTrack);
        const titleMarkup = trackTitleHtml(title, link);
        if (titleMarkup !== this.trackTitleMarkup) {
            this.trackTitleMarkup = titleMarkup;
            $("#now-playing-title").html(titleMarkup);
        }
        const controllerTitleMarkup = song ? titleMarkup : trackTitleHtml(title, controllerTrackLink(currentTrack));
        if (controllerTitleMarkup !== this.controllerTitleMarkup) {
            this.controllerTitleMarkup = controllerTitleMarkup;
            $("#controller-title").html(controllerTitleMarkup).attr("title", title);
        }
        const text = {
            "#controller-description": artist,
            "#now-playing-description": artist,
            "#controller-station": song?.station ?? "",
            "#now-playing-station": song?.station ?? "",
            "#now-playing-radio-status": error ? `${localeTexts.radio.metadataFailed} (AUDIO_RADIO_METADATA_FAILED · ${error})` : "",
        };
        for (const [selector, value] of Object.entries(text)) {
            const element = $(selector);
            if (element.text() !== value) element.text(value);
        }
        $("#playback-controller").toggleClass("is-radio", Boolean(station));
        $("#controller-station").prop("hidden", !song);
        $("#now-playing-station").prop("hidden", !song);
        $("#now-playing-radio-status").prop("hidden", !error);

        const recent = station && !this.isPaused && this.isPlaying() ? this.radioRecent : null;
        if (this.renderedRadioRecent === recent && this.renderedRadioSong === song) return;
        this.renderedRadioRecent = recent;
        this.renderedRadioSong = song;
        const previousSongs = (recent ?? []).filter(entry =>
            !song || entry.stationId !== song.stationId || entry.artist !== song.artist || entry.title !== song.title);
        const history = previousSongs.map(song => `<div class="radio-recent-song">
            <div class="track-info">
                ${trackTitleHtml(song.title, radioSongLink(song))}
                <p class="description">${escapeHtml(song.artist)} · ${escapeHtml(song.station)}</p>
            </div>
        </div>`).join("");
        if (history !== this.radioHistoryMarkup) {
            this.radioHistoryMarkup = history;
            $("#radio-recent-list").html(history);
            $("#radio-recent-section").prop("hidden", !history);
        }
    }

    updateInfo() {
        const currentTrack = this.currentTrack;
        this.updateTrackDetails();
        const elementsToUpdate = {
            "#end-time": currentTrack
                ? currentTrack?.isStream
                    ? "∞"
                    : msToReadableTime(currentTrack.length)
                : "00:00",
            "#play-pause-btn":
                this.isPaused || !currentTrack ? "play_circle" : "pause_circle",
            "#repeat-btn": this.repeat == "track" ? "repeat_one" : "repeat",
        };

        Object.keys(elementsToUpdate).forEach((selector) => {
            const $element = $(selector);
            const newValue = elementsToUpdate[selector];
            if ($element.text() !== newValue) {
                $element.text(newValue);
            }
        });

        const playLabel = this.isPaused || !currentTrack ? localeTexts.play : localeTexts.pause;
        $("#play-pause-btn").attr("title", playLabel).siblings(".label").text(playLabel);
        $("#repeat-btn").attr("title", localeTexts.repeatModes[this.repeat] ?? localeTexts.repeatModes.off);

        $("#autoplay-btn").toggleClass("active", this.autoplay)

        if (this.isPaused || !currentTrack) {
            this.timer.stop();
            this.updateTime();
        } else {
            this.timer.start();
        }

        $("#control-info").css("opacity", currentTrack ? "1" : "0");
        this.repeat == "off"
            ? $("#repeat-btn").removeClass("active")
            : $("#repeat-btn").addClass("active");
    }

    updateImage(selector, artworkUrl) {
        const src = imageUrl(artworkUrl);
        if (src) {
            $(selector).fadeIn(200, function () {
                $(this).attr("src", src);
            });
        } else {
            $(selector).fadeOut(200, function () {
                $(this).removeAttr("src");
            });
        }
    }

    updateChannelMemberView() {
        const channelMemberView = $("#channel-members");
        const usersList = Object.values(this.users).filter(
            (user) => user.userId !== this.userId
        );

        channelMemberView.empty();

        usersList.slice(0, 4).forEach((user) => {
            channelMemberView.append(`
                <div class="avatar">
                    <p class="name">${escapeHtml(user.name)}</p>
                    <img src="${escapeHtml(imageUrl(user.avatarUrl, "/static/img/notFound.png"))}" alt="${escapeHtml(user.name)}">
                </div>
            `);
        });

        if (usersList.length > 4) {
            const extraCount = usersList.length - 4;
            channelMemberView.append(`
                <div class="avatar extra">
                    <p class="name">${escapeHtml(formatString(localeTexts.moreMembers, extraCount))}</p>
                    <p>+${extraCount}</p>
                </div>
            `);
        }
    }
}
