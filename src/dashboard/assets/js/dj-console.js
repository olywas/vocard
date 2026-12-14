const DJ_MIN_GAIN = -0.25;
const DJ_MAX_GAIN = 1;
const DJ_PRIMARY_EFFECTS = ["karaoke", "tremolo", "vibrato", "rotation", "nightcore", "vaporwave"];
const DJ_EFFECT_FADE_TIMES = ["0", "500", "1000", "2000", "3000"];
const DJ_EQ_PRESETS = {
    bass: [0.18, 0.21, 0.2, 0.15, 0.08, 0.03, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    voice: [-0.08, -0.06, -0.04, -0.02, 0, 0.03, 0.06, 0.09, 0.12, 0.14, 0.12, 0.09, 0.03, 0, 0],
    vCurve: [0.2, 0.16, 0.12, 0.08, 0.04, 0, -0.03, -0.05, -0.06, -0.04, 0, 0.04, 0.08, 0.12, 0.15],
};

function djClamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
}

class DjMixer {
    constructor({ equalizer, speed, pitch } = {}) {
        this.equalizer = Array.from({ length: 15 }, (_, index) => {
            const gain = equalizer?.[index];
            return Number.isFinite(gain) ? djClamp(gain, DJ_MIN_GAIN, DJ_MAX_GAIN) : 0;
        });
        this.speed = Number.isFinite(speed) ? djClamp(speed, 0.5, 2) : 1;
        this.pitch = Number.isFinite(pitch) ? djClamp(pitch, 0.5, 2) : 1;
    }

    get semitones() {
        return Math.round(12 * Math.log2(this.pitch));
    }

    step(field, direction) {
        if (field === "pitch") return 2 ** (djClamp(this.semitones + direction, -12, 12) / 12);
        return djClamp(Math.round(this.speed * 100 + direction) / 100, 0.5, 2);
    }

    groupGain(group) {
        const bands = this.equalizer.slice(group * 5, group * 5 + 5);
        return Math.round(bands.reduce((sum, gain) => sum + gain, 0) / bands.length * 1000) / 1000;
    }

    changeBand(band, gain) {
        const equalizer = this.equalizer.slice();
        equalizer[band] = djClamp(gain, DJ_MIN_GAIN, DJ_MAX_GAIN);
        return equalizer;
    }

    changeGroup(group, gain) {
        const equalizer = this.equalizer.slice();
        equalizer.fill(djClamp(gain, DJ_MIN_GAIN, DJ_MAX_GAIN), group * 5, group * 5 + 5);
        return equalizer;
    }

    get preset() {
        return Object.keys(DJ_EQ_PRESETS).find(name =>
            DJ_EQ_PRESETS[name].every((gain, index) => Math.abs(gain - this.equalizer[index]) < 0.0001)) ?? "custom";
    }

    applyPreset(name) {
        return Object.hasOwn(DJ_EQ_PRESETS, name) ? DJ_EQ_PRESETS[name].slice() : null;
    }
}

function djSeekable(track) {
    return Boolean(track && !track.isStream && Number.isFinite(track.length) && track.length > 0);
}

class DjCues {
    constructor() {
        this.points = [null, null, null];
        this.active = null;
    }

    updateTrack(track, playbackId) {
        const identity = djSeekable(track) ? playbackId ?? track : null;
        if (identity === this.identity) return;
        this.identity = identity;
        this.length = identity === null ? 0 : track.length;
        this.points = [null, null, null];
        this.active = null;
    }

    activate(index, position) {
        if (!this.identity || !Number.isFinite(position)) return null;
        const cue = this.points[index];
        this.active = index;
        if (cue !== null) return cue;
        this.points[index] = djClamp(Math.trunc(position), 0, this.length - 1);
        return null;
    }
}

const DJ_MILLISECONDS_PER_TURN = 24_000;
const DJ_DRAG_THRESHOLD = 3;

class DjScrubGesture {
    constructor(event, bounds, playback, position, length) {
        this.id = event.pointerId;
        this.playback = playback;
        this.label = Boolean(event.target.closest(".dj-vinyl-label"));
        this.startX = event.clientX;
        this.startY = event.clientY;
        this.startPosition = djClamp(position, 0, length - 1);
        this.position = this.startPosition;
        this.rotation = 0;
        this.length = length;
        this.width = bounds.width;
        this.centerX = bounds.left + bounds.width / 2;
        this.centerY = bounds.top + bounds.height / 2;
        this.lastAngle = this.angleAt(event);
    }

    angleAt({ clientX, clientY }) {
        const x = clientX - this.centerX;
        const y = clientY - this.centerY;
        if (Math.hypot(x, y) < this.width * 0.1) return null;
        return Math.atan2(y, x) * 180 / Math.PI;
    }

    move(event) {
        const x = event.clientX - this.startX;
        const distance = this.label ? Math.abs(x) : Math.hypot(x, event.clientY - this.startY);
        if (!this.moved && distance < DJ_DRAG_THRESHOLD) return;
        this.moved = true;

        if (this.label) {
            this.rotation = x / this.width * 360;
            this.position = djClamp(this.startPosition + x / this.width * this.length, 0, this.length - 1);
            return;
        }

        const previous = this.lastAngle;
        this.lastAngle = this.angleAt(event);
        if (previous === null || this.lastAngle === null) return;
        const delta = (this.lastAngle - previous + 540) % 360 - 180;
        this.rotation += delta;
        this.position = djClamp(this.position + delta / 360 * DJ_MILLISECONDS_PER_TURN, 0, this.length - 1);
    }
}

function djNextTrack({ queue, currentQueuePosition, repeat }) {
    return repeat === "track" ? undefined : queue[currentQueuePosition + 1];
}

function djEffectChange(tag, active) {
    return tag === "none" ? { type: "resetEffects" } : { type: active ? "remove" : "add", tag };
}

function djEffectGroups(tags) {
    return {
        primary: DJ_PRIMARY_EFFECTS.filter(tag => tags.includes(tag)),
        extra: tags.filter(tag => !DJ_PRIMARY_EFFECTS.includes(tag)),
    };
}

class DjWrites {
    constructor(send, changed, timedOut, canSend = () => true) {
        this.send = send;
        this.changed = changed;
        this.timedOut = timedOut;
        this.canSend = canSend;
        this.id = `dj-${Date.now().toString(36)}`;
        this.sequence = 0;
        this.queue = [];
    }

    submit(type, fields = {}) {
        const last = this.queue.at(-1);
        if ((type === "mixer" || type === "transition") && last?.type === type) {
            Object.assign(last, fields);
        } else {
            this.queue.push({ op: "updateFilter", type, requestId: `${this.id}-${++this.sequence}`, ...fields });
        }
        this.flush();
        this.changed();
    }

    flush() {
        if (this.pending || !this.queue.length) return;
        if (!this.canSend()) {
            this.reset();
            return;
        }
        this.pending = this.queue.shift();
        this.timeout = setTimeout(() => {
            const reference = this.pending.requestId;
            this.pending = null;
            this.timedOut(reference);
            this.flush();
            this.changed();
        }, 5000);
        this.send(this.pending);
    }

    accept(event) {
        if (!this.pending || this.pending.requestId !== event.requestId) return false;
        clearTimeout(this.timeout);
        this.pending = null;
        this.flush();
        this.changed();
        return true;
    }

    draft(type) {
        const result = {};
        for (const command of [this.pending, ...this.queue]) {
            if (command?.type !== type) continue;
            const { op, requestId, type: kind, ...fields } = command;
            Object.assign(result, fields);
        }
        return result;
    }

    has(type) {
        return this.pending?.type === type || this.queue.some(command => command.type === type);
    }

    get effectChange() {
        return [this.pending, ...this.queue].find(command => ["add", "remove", "resetEffects"].includes(command?.type));
    }

    discard(type) {
        this.queue = this.queue.filter(command => command.type !== type);
        if (this.pending?.type === type) {
            clearTimeout(this.timeout);
            this.pending = null;
            this.flush();
        }
    }

    reset() {
        clearTimeout(this.timeout);
        this.pending = null;
        this.queue.length = 0;
    }
}

class DjConsole {
    constructor(page, player) {
        this.page = page;
        this.player = player;
        this.nodes = Object.fromEntries(Array.from(page.querySelectorAll("[data-dj-part]"),
            element => [element.dataset.djPart, element]));
        this.bands = Array.from(page.querySelectorAll("[data-dj-band]"));
        this.knobs = Array.from(page.querySelectorAll("[data-dj-knob]"));
        this.pads = Array.from(page.querySelectorAll("[data-dj-pad]"));
        this.steps = Array.from(page.querySelectorAll("[data-dj-step]"));
        const language = document.documentElement.lang;
        this.tempoNumber = new Intl.NumberFormat(language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
        this.durationNumber = new Intl.NumberFormat(language, { maximumFractionDigits: 2 });
        this.cues = new DjCues();
        this.writes = new DjWrites(message => this.player.send(message), () => this.render(), reference => {
            this.showIssue(`${localeTexts.dj.timeout} DJ_UPDATE_TIMEOUT · ${reference}`);
        }, () => this.canControl);
        this.bind();
        this.reset();
    }

    reset() {
        this.ready = false;
        this.playbackToken = null;
        this.playbackTrack = null;
        this.mixer = new DjMixer();
        this.transition = { enabled: false, duration: 4, active: false };
        this.previewGain = null;
        this.previewDuration = null;
        this.gesture = null;
        this.scrubRotation = 0;
        this.clearSeek();
        this.writes.reset();
        this.showIssue("");
        this.render();
    }

    get mixerDraft() {
        return new DjMixer({ ...this.mixer, ...this.writes.draft("mixer") });
    }

    get transitionDraft() {
        return { ...this.transition, ...this.writes.draft("transition") };
    }

    get canControl() {
        return Boolean(this.ready && this.player.guildId && this.player.isConnected && this.player.isDJ);
    }

    get currentTrack() {
        return this.ready ? this.player.currentTrack : null;
    }

    get playbackId() {
        return this.currentTrack === this.playbackTrack ? this.playbackToken : null;
    }

    get canSeek() {
        return this.canControl && djSeekable(this.currentTrack);
    }

    get deckPosition() {
        return this.seekTarget ?? this.player.currentPosition ?? 0;
    }

    clearSeek() {
        clearTimeout(this.seekTimeout);
        this.seekTarget = null;
    }

    seek(position) {
        this.clearSeek();
        this.seekTarget = Math.trunc(position);
        this.seekTimeout = setTimeout(() => {
            this.clearSeek();
            this.renderPosition();
        }, 5000);
        this.player.seekTo(this.seekTarget, this.playbackId);
        this.renderPosition();
    }

    syncPlayback() {
        const track = this.currentTrack;
        const playbackId = this.playbackId;
        const playback = playbackId ?? track;
        const trackChanged = this.playback !== playback;
        const canControl = this.canControl;
        if (!canControl) {
            this.previewGain = null;
            this.previewDuration = null;
            this.writes.reset();
        } else if (trackChanged) {
            this.writes.discard("transitionNow");
        }
        if (!canControl || trackChanged) {
            this.gesture = null;
            this.clearSeek();
        }
        if (trackChanged) this.scrubRotation = 0;
        this.playback = playback;
        this.cues.updateTrack(track, playbackId);
    }

    receive(data) {
        if (data.op === "initPlayer") {
            this.ready = Boolean(data.mixer && data.transition);
            if (!this.ready) this.reset();
        }
        if (data.op === "initPlayer" || data.op === "trackUpdate") {
            const track = this.currentTrack;
            const matches = data.op === "initPlayer" || data.trackId === track?.trackId;
            if (track && matches && typeof data.playbackId === "string" && data.playbackId.length) {
                this.playbackTrack = track;
                this.playbackToken = data.playbackId;
            } else {
                this.playbackTrack = null;
                this.playbackToken = null;
            }
        }
        if (data.mixer) this.mixer = new DjMixer(data.mixer);
        if (data.transition) this.transition = data.transition;
        this.syncPlayback();
        if (data.op === "updateFilter") {
            const ownEvent = String(data.requesterId) === this.page.dataset.djUser;
            if (data.requesterId == null || ownEvent) this.writes.accept(data);
        }
        if (data.op === "updatePosition" && data.position === this.seekTarget) this.clearSeek();
        if (data.op === "errorMsg" && data.requestId != null && this.writes.accept(data)) {
            this.showIssue(data.msg);
        }
        this.render();
    }

    showIssue(message) {
        this.nodes.issue.textContent = message;
        this.nodes.issue.hidden = !message;
    }

    submit(type, fields) {
        if (!this.canControl) return;
        this.showIssue("");
        this.writes.submit(type, fields);
    }

    submitEffect(tag, active = false) {
        const { type, ...fields } = djEffectChange(tag, active);
        this.submit(type, { ...fields, fadeMs: this.effectFadeMs });
    }

    bind() {
        const page = this.page;
        page.addEventListener("click", event => {
            const button = event.target.closest("button");
            if (!button || button.disabled) return;
            const { djStep, djField, djEffect, djPad, djPart } = button.dataset;
            if (djStep) {
                const value = this.mixerDraft.step(djField, Number(djStep));
                this.submit("mixer", { [djField]: value });
            } else if (djEffect) {
                this.submitEffect(djEffect, button.getAttribute("aria-pressed") === "true");
            } else if (djPad !== undefined && this.canSeek) {
                const position = this.cues.activate(Number(djPad), this.deckPosition);
                if (position !== null) this.seek(position);
                this.renderPads();
            } else if (djPart === "reset-effects") {
                this.submitEffect("none");
            } else if (djPart === "reset-eq") {
                this.previewGain = null;
                this.submit("mixer", { equalizer: Array(15).fill(0) });
            } else if (djPart === "switch-mode") {
                this.showPads(this.nodes["pads-panel"].hidden);
            } else if (djPart === "effects-more") {
                this.moreEffects = !this.moreEffects;
                this.renderEffects();
            } else if (djPart === "graph-toggle") {
                this.showGraph(this.nodes.graph.hidden);
            } else if (djPart === "transition-now" && this.canTransition()) {
                this.submit("transitionNow", { playbackId: this.playbackId });
            }
        });

        for (const [controls, selector] of [[this.bands, "band"], [this.knobs, "group"]]) {
            for (const control of controls) {
                const index = Number(control.dataset.djBand ?? control.dataset.djKnob);
                const update = () => {
                    const value = Number(control.value);
                    const gain = value < 0 ? value * 0.25 / 100 : value / 100;
                    const mixer = this.mixerDraft;
                    return selector === "band" ? mixer.changeBand(index, gain) : mixer.changeGroup(index, gain);
                };
                control.addEventListener("input", () => {
                    this.previewGain = update();
                    this.renderEq();
                });
                control.addEventListener("change", () => {
                    const equalizer = update();
                    this.previewGain = null;
                    this.submit("mixer", { equalizer });
                });
            }
        }

        this.nodes["eq-mode"].addEventListener("change", event => {
            const knobs = event.target.value === "knobs";
            this.nodes.bands.hidden = knobs;
            this.nodes.knobs.hidden = !knobs;
        });
        this.nodes["eq-preset"].addEventListener("change", event => {
            const equalizer = this.mixerDraft.applyPreset(event.target.value);
            if (!equalizer) return;
            this.previewGain = null;
            this.submit("mixer", { equalizer });
        });
        this.nodes["transition-enabled"].addEventListener("change", event => {
            this.submit("transition", { enabled: event.target.checked, duration: this.transitionDraft.duration });
        });
        this.nodes.duration.addEventListener("input", event => {
            this.previewDuration = Number(event.target.value);
            this.renderTransition();
        });
        this.nodes.duration.addEventListener("change", event => {
            this.previewDuration = null;
            this.submit("transition", { enabled: this.transitionDraft.enabled, duration: Number(event.target.value) });
        });

        this.bindEffectFade();
        this.bindDeck();
    }

    bindEffectFade() {
        const select = this.nodes["effect-fade-time"];
        const user = this.page.dataset?.djUser;
        const key = user ? `vocard.dj.effectFade.${user}` : null;
        const saved = key ? preferences.getItem(key) : null;
        select.value = DJ_EFFECT_FADE_TIMES.includes(saved) ? saved : "1000";
        this.effectFadeMs = Number(select.value);
        select.addEventListener("change", () => {
            if (!DJ_EFFECT_FADE_TIMES.includes(select.value)) return;
            this.effectFadeMs = Number(select.value);
            if (key) preferences.setItem(key, select.value);
        });
    }

    bindDeck() {
        const record = this.nodes.record;
        record.addEventListener("dragstart", event => event.preventDefault());
        record.addEventListener("pointerdown", event => {
            if (event.button !== 0 || !event.isPrimary || !this.canSeek) return;
            const bounds = record.getBoundingClientRect();
            if (!bounds.width) return;
            record.focus({ preventScroll: true });
            record.setPointerCapture(event.pointerId);
            this.gesture = new DjScrubGesture(event, bounds, this.playback, this.deckPosition, this.currentTrack.length);
            this.renderPosition();
        });
        record.addEventListener("pointermove", event => {
            if (this.gesture?.id !== event.pointerId || !this.canSeek) return;
            if (!this.gesture.label) {
                for (const sample of event.getCoalescedEvents?.() ?? []) this.gesture.move(sample);
            }
            this.gesture.move(event);
            this.renderPosition();
        });
        record.addEventListener("pointerup", event => {
            const gesture = this.gesture;
            if (gesture?.id !== event.pointerId) return;
            this.gesture = null;
            if (this.canSeek && gesture.playback === (this.playbackId ?? this.currentTrack)) {
                gesture.move(event);
                this.scrubRotation = ((this.scrubRotation ?? 0) + gesture.rotation) % 360;
                if (Math.round(gesture.position) !== Math.round(gesture.startPosition)) {
                    return this.seek(Math.round(gesture.position));
                }
            }
            this.renderPosition();
        });
        for (const type of ["pointercancel", "lostpointercapture"]) {
            record.addEventListener(type, event => {
                if (this.gesture?.id !== event.pointerId) return;
                this.gesture = null;
                this.renderPosition();
            });
        }
        record.addEventListener("keydown", event => {
            if (!this.canSeek || event.altKey || event.ctrlKey || event.metaKey) return;
            const length = this.currentTrack.length;
            const current = this.deckPosition;
            const positions = { ArrowRight: current + 5000, ArrowUp: current + 5000,
                ArrowLeft: current - 5000, ArrowDown: current - 5000, Home: 0, End: length - 1 };
            if (!Object.hasOwn(positions, event.key)) return;
            event.preventDefault();
            event.stopPropagation();
            this.seek(djClamp(positions[event.key], 0, length - 1));
        });
    }

    showPads(show) {
        this.nodes["switch-mode"].setAttribute("aria-pressed", String(show));
        this.nodes.effects.hidden = show;
        this.nodes["effects-title"].hidden = show;
        this.nodes["effects-fade"].hidden = show;
        this.nodes["reset-effects"].hidden = show;
        this.nodes["pads-panel"].hidden = !show;
        this.nodes["pads-title"].hidden = !show;
        this.renderEffects();
    }

    showGraph(show) {
        this.nodes["graph-toggle"].setAttribute("aria-expanded", String(show));
        this.nodes.graph.closest("[data-dj-block]").classList.toggle("is-expanded", show);
        this.nodes.graph.hidden = !show;
        this.nodes["transition-now"].hidden = !show;
    }

    render() {
        this.syncPlayback();
        this.nodes["access-state"].hidden = this.canControl;
        this.nodes["access-state"].textContent = this.ready ? localeTexts.dj.readOnly : localeTexts.dj.connect;
        this.nodes.record.setAttribute("aria-disabled", String(!this.canSeek));
        this.nodes.record.tabIndex = this.canSeek ? 0 : -1;
        this.renderCover(this.nodes.cover, this.currentTrack);
        this.renderPosition();
        this.renderTuning();
        this.renderEffects();
        this.renderPads();
        this.renderEq();
        this.renderTransition();
    }

    renderCover(element, track) {
        const src = imageUrl(track?.artworkUrl);
        if (element.dataset.artwork !== src) {
            element.dataset.artwork = src;
            if (src) {
                delete element.dataset.replaced;
                element.src = src;
            } else {
                element.removeAttribute("src");
            }
        }
        element.hidden = !src;
    }

    renderPosition() {
        const length = this.currentTrack?.length || 0;
        const preview = this.gesture?.position;
        const position = Math.round(djClamp(preview ?? this.deckPosition, 0, length));
        const text = msToReadableTime(position);
        const max = String(Math.floor(length / 1000));
        const spinning = Boolean(this.currentTrack && this.player.isConnected && !this.player.isPaused && !this.gesture);
        this.nodes.record.setAttribute("data-dj-spinning", String(spinning));
        this.nodes.record.setAttribute("aria-valuemax", max);
        this.nodes.record.setAttribute("aria-valuenow", String(Math.floor(position / 1000)));
        this.nodes.record.setAttribute("aria-valuetext", text);
        const rotation = (this.scrubRotation ?? 0) + (this.gesture?.rotation ?? 0);
        this.nodes.record.style.setProperty("--dj-scrub", `${rotation}deg`);
        this.nodes["scrub-time"].hidden = preview === undefined;
        this.nodes["scrub-time"].textContent = text;
    }

    renderTuning() {
        const mixer = this.mixerDraft;
        this.nodes.speed.textContent = `${this.tempoNumber.format(mixer.speed)}×`;
        this.nodes.pitch.textContent = `${mixer.semitones > 0 ? "+" : ""}${mixer.semitones} ${localeTexts.dj.semitones}`;
        for (const button of this.steps) {
            const field = button.dataset.djField;
            button.disabled = !this.canControl || mixer.step(field, Number(button.dataset.djStep)) === mixer[field];
        }
    }

    renderEffects() {
        const all = this.ready ? this.player.availableFilters.map(({ tag }) => tag) : DJ_PRIMARY_EFFECTS;
        const { primary, extra } = djEffectGroups(all);
        const active = this.player.filters;
        const change = this.writes.effectChange;
        this.renderEffectList(this.nodes.effects, primary, active, change);
        this.renderEffectList(this.nodes["effects-extra"], extra, active, change);
        const more = this.nodes["effects-more"];
        const visible = Boolean(extra.length && !this.nodes.effects.hidden);
        const expanded = visible && Boolean(this.moreEffects);
        const activeCount = active.filter(filter => extra.includes(filter.tag)).length;
        more.hidden = !visible;
        more.setAttribute("aria-expanded", String(expanded));
        more.classList.toggle("has-active", activeCount > 0);
        const label = expanded ? localeTexts.dj.effectsLess : localeTexts.dj.effectsMore;
        more.textContent = !expanded && activeCount ? `${label} (${activeCount})` : label;
        more.setAttribute("aria-label", activeCount ? `${more.textContent} · ${localeTexts.dj.effectsExtraActive}` : label);
        this.nodes["effects-extra"].hidden = !expanded;
        const reset = this.nodes["reset-effects"];
        reset.disabled = !this.canControl || !active.length || Boolean(change);
        reset.setAttribute("aria-busy", String(change?.type === "resetEffects"));
    }

    renderEffectList(list, tags, active, change) {
        const key = tags.join(";");
        if (list.dataset.filters !== key) {
            list.dataset.filters = key;
            list.replaceChildren(...tags.map(tag => {
                const icon = document.createElement("span");
                const label = document.createElement("span");
                const button = document.createElement("button");
                const effect = Object.hasOwn(EFFECT_ICONS, tag) ? EFFECT_ICONS[tag] : { icon: "graphic_eq", text: tag };
                icon.className = "material-symbols-outlined";
                icon.setAttribute("aria-hidden", "true");
                icon.textContent = effect.icon;
                label.textContent = capitalize(effect.text);
                button.type = "button";
                button.dataset.djEffect = tag;
                button.append(icon, label);
                return button;
            }));
        }
        for (const button of list.children) {
            const tag = button.dataset.djEffect;
            const pressed = active.some(filter => filter.tag === tag);
            button.setAttribute("aria-pressed", String(pressed));
            button.setAttribute("aria-busy", String(change?.tag === tag || (pressed && change?.type === "resetEffects")));
            button.disabled = !this.canControl || Boolean(change);
        }
    }

    renderPads() {
        for (const [index, pad] of this.pads.entries()) {
            const position = this.cues.points[index];
            const text = position === null ? "+" : msToReadableTime(position);
            pad.lastElementChild.textContent = text;
            pad.setAttribute("aria-label", `${pad.firstElementChild.textContent} · ${position === null ? localeTexts.dj.saveCue : text}`);
            pad.classList.toggle("is-current", index === this.cues.active);
            pad.disabled = !this.canSeek;
        }
    }

    renderEq() {
        const mixer = new DjMixer({ equalizer: this.previewGain ?? this.mixerDraft.equalizer });
        for (const [controls, gains] of [[this.bands, mixer.equalizer], [this.knobs, this.knobs.map((_, index) => mixer.groupGain(index))]]) {
            for (const [index, input] of controls.entries()) {
                const gain = gains[index];
                const value = Math.round(gain < 0 ? gain * 400 : gain * 100);
                input.value = value;
                input.disabled = !this.canControl;
                const text = `${gain > 0 ? "+" : ""}${Math.round(gain * 100)}%`;
                input.setAttribute("aria-valuetext", text);
                if (input.dataset.djKnob !== undefined) {
                    input.parentElement.style.setProperty("--dj-gain-angle", `${value * 1.35}deg`);
                    input.parentElement.style.setProperty("--dj-fill-angle", `${(value + 100) * 1.35}deg`);
                    input.parentElement.querySelector("output").textContent = text;
                } else {
                    input.style.setProperty("--dj-band-level", `${(value + 100) / 2}%`);
                }
            }
        }
        this.nodes["reset-eq"].disabled = !this.canControl || mixer.equalizer.every(value => value === 0);
        this.nodes["eq-preset"].value = mixer.preset;
        this.nodes["eq-preset"].disabled = !this.canControl;
    }

    canTransition() {
        return this.canSeek && Boolean(this.playbackId) && !this.player.isPaused && !this.transition.active && !this.writes.has("transitionNow")
            && djSeekable(djNextTrack(this.player));
    }

    renderTransition() {
        const { enabled, duration } = this.transitionDraft;
        const seconds = this.previewDuration ?? duration;
        this.nodes["transition-enabled"].checked = enabled;
        this.nodes["transition-enabled"].disabled = !this.canControl;
        this.nodes.duration.value = seconds;
        this.nodes.duration.disabled = !this.canControl;
        this.nodes.duration.style.setProperty("--dj-duration", `${(seconds - 1) * 100 / 11}%`);
        this.nodes["duration-value"].textContent = `${seconds} s`;
        this.nodes["transition-now"].disabled = !this.canTransition();
        const current = this.currentTrack;
        const next = current ? djNextTrack(this.player) : null;
        for (const [key, track] of [["current", current], ["next", next]]) {
            this.renderCover(this.nodes[`${key}-cover`], track);
            this.nodes[`${key}-title`].textContent = track?.title || localeTexts.dj.noTrack;
        }
        const half = this.durationNumber.format(seconds / 2);
        this.nodes["fade-out"].textContent = formatString(localeTexts.dj.fadeOut, half);
        this.nodes["fade-in"].textContent = formatString(localeTexts.dj.fadeIn, half);
    }
}
