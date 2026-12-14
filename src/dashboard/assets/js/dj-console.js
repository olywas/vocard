const DJ_MIN_GAIN = -0.25;
const DJ_MAX_GAIN = 1;
const DJ_ALTERNATIVE = { nightcore: "vaporwave", vaporwave: "nightcore", rotation: "8d", "8d": "rotation" };
const DJ_EFFECTS = ["karaoke", "8d", "tremolo", "vibrato", "rotation", "nightcore", "vaporwave", "distortion", "lowpass"];
const DJ_EFFECT_FADE_MAX = 5000;
const DJ_GRAPH_CONTEXT_MS = 2000;
// Lavaplayer 2.2.7 Equalizer, 48 kHz. Each row is [beta, alpha, gamma]
// from the running float filter. Low bands are sensitive to rounding.
const DJ_EQ_COEFFICIENTS = [
    [0.9984754920005798, 0.0007622666889801621, 1.998464822769165],
    [0.9975618720054626, 0.001219076686538756, 1.9975345134735107],
    [0.9961625933647156, 0.0019186930730938911, 1.9960947036743164],
    [0.9939157962799072, 0.0030421072151511908, 1.993744969367981],
    [0.9902830719947815, 0.004858464002609253, 1.9898465871810913],
    [0.9848589897155762, 0.007570513524115086, 1.983796238899231],
    [0.9758851528167725, 0.012057436630129814, 1.973177194595337],
    [0.9622852206230164, 0.01885739155113697, 1.9556164741516113],
    [0.9408093094825745, 0.029595334082841873, 1.9242054224014282],
    [0.9070205688476562, 0.04648970440030098, 1.8653476238250732],
    [0.8586800694465637, 0.07065998017787933, 1.7600401639938354],
    [0.7840961217880249, 0.10795194655656815, 1.5450725555419922],
    [0.6833286285400391, 0.15833570063114166, 1.1426447629928589],
    [0.552675187587738, 0.22366240620613098, 0.40186190605163574],
    [0.4181188941001892, 0.2909405529499054, -0.7090594172477722],
];
const DJ_EQ_HZ = [25, 40, 63, 100, 160, 250, 400, 630, 1000, 1600, 2500, 4000, 6300, 10000, 16000];

// For each parallel IIR section, divide numerator and denominator by z^-1.
// Sum complex amplitudes with the dry signal BEFORE converting to decibels.
function djEqWeights(hz) {
    const omega = 2 * Math.PI * hz / 48000;
    const cos = Math.cos(omega), sin = Math.sin(omega);
    return DJ_EQ_COEFFICIENTS.map(([beta, alpha, gamma]) => {
        const d = (1 + beta) * cos - gamma;
        const e = (1 - beta) * sin;
        const scale = 8 * alpha * sin / (d * d + e * e);
        return [scale * e, scale * d];
    });
}

function djEqDb(gains, weights) {
    let real = 1, imaginary = 0;
    for (let i = 0; i < gains.length; i++) {
        real += gains[i] * weights[i][0];
        imaginary += gains[i] * weights[i][1];
    }
    return 20 * Math.log10(Math.max(1e-6, Math.hypot(real, imaginary)));
}

// Start with broad shapes on an octave scale. Cut the other bands instead
// of boosting the loudest one. Account for adjacent filters at each center.
function djEqProfile(shape) {
    const target = DJ_EQ_HZ.map(hz => shape(hz));
    const peak = Math.max(...target);
    return target.map((db, i) => {
        const overlap = djEqWeights(DJ_EQ_HZ[i]).reduce((sum, [real]) => sum + real, 0);
        const gain = (10 ** ((db - peak) / 20) - 1) / overlap;
        return Math.round(gain * 10000) / 10000;
    });
}

function djBell(hz, center, width) {
    return Math.exp(-0.5 * (Math.log2(hz / center) / width) ** 2);
}

const DJ_EQ_PRESETS = {
    flat: Array(15).fill(0),
    bass: djEqProfile(hz => 5.5 / (1 + (hz / 165) ** 3)),
    voice: djEqProfile(hz => 4.5 * djBell(hz, 1800, 1.5) - 2 / (1 + (hz / 140) ** 3)),
    vCurve: djEqProfile(hz => -5 * djBell(hz, 850, 1.95)),
    warm: djEqProfile(hz => 3.5 * djBell(hz, 240, 1.65) - 1.5 * djBell(hz, 9000, 1.45)),
    clarity: djEqProfile(hz => 3.8 * djBell(hz, 4700, 1.28) - 1.4 * djBell(hz, 340, 1.1)),
    soft: djEqProfile(hz => -5.5 * djBell(hz, 7200, 1.16)),
};

function djClamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
}

const DJ_MIXER_RANGES = {
    speed: { min: 50, max: 200, pixelsPerStep: 8 },
    pitch: { min: -12, max: 12, pixelsPerStep: 12 },
    equalizer: { min: -100, max: 100, pixelsPerStep: 2 },
};

function djGroupMean(bands) {
    return Math.round(bands.reduce((sum, gain) => sum + gain, 0) / bands.length * 1000) / 1000;
}

function djGainToSlider(gain) {
    return Math.round(gain < 0 ? gain * 400 : gain * 100);
}

function djSliderToGain(value) {
    return value < 0 ? value / 400 : value / 100;
}

class DjMixerGesture {
    constructor(event, control, field, index, value) {
        this.id = event.pointerId;
        this.control = control;
        this.field = field;
        this.index = index;
        this.start = value;
        this.raw = value;
        this.range = DJ_MIXER_RANGES[field];
        this.x = event.clientX;
        this.y = event.clientY;
        this.axis = field === "equalizer" ? null : "x";
        if (field === "equalizer") {
            const bounds = control.getBoundingClientRect();
            this.centerX = bounds.left + bounds.width / 2;
            this.centerY = bounds.top + bounds.height / 2;
            this.radius = Math.min(bounds.width, bounds.height) / 2;
            this.turn = Math.hypot(this.x - this.centerX, this.y - this.centerY) >= this.radius * 0.6;
            this.angle = this.angleAt(event);
        }
    }

    angleAt({ clientX, clientY }) {
        const x = clientX - this.centerX;
        const y = clientY - this.centerY;
        return Math.hypot(x, y) >= this.radius * 0.25 ? Math.atan2(y, x) * 180 / Math.PI : null;
    }

    move(event) {
        const x = event.clientX - this.x;
        const y = this.y - event.clientY;
        const distance = this.field === "equalizer" ? Math.hypot(x, y) : Math.abs(x);
        if (!this.moved && distance < 3) return;
        this.moved = true;
        this.x = event.clientX;
        this.y = event.clientY;

        let steps;
        if (this.turn) {
            const previous = this.angle;
            this.angle = this.angleAt(event);
            if (previous === null || this.angle === null) return;
            const degrees = (this.angle - previous + 540) % 360 - 180;
            steps = degrees / 1.35;
        } else {
            this.axis ??= Math.abs(x) >= Math.abs(y) ? "x" : "y";
            steps = (this.axis === "x" ? x : y) / this.range.pixelsPerStep;
        }
        this.raw = djClamp(this.raw + steps, this.range.min, this.range.max);
    }

    get value() {
        return Math.round(this.raw);
    }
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
        return djGroupMean(this.equalizer.slice(group * 5, group * 5 + 5));
    }

    changeBand(band, gain) {
        const equalizer = this.equalizer.slice();
        equalizer[band] = djClamp(gain, DJ_MIN_GAIN, DJ_MAX_GAIN);
        return equalizer;
    }

    changeGroup(group, gain, shape) {
        const equalizer = this.equalizer.slice();
        const start = group * 5;
        const bands = shape ?? equalizer.slice(start, start + 5);
        const mean = bands.reduce((sum, value) => sum + value, 0) / bands.length;
        const target = djClamp(gain, DJ_MIN_GAIN, DJ_MAX_GAIN);
        // Keep the five offsets. Compress them together only at a hard limit.
        const above = Math.max(...bands) - mean;
        const below = mean - Math.min(...bands);
        const scale = Math.min(1, above > 0 ? (DJ_MAX_GAIN - target) / above : 1,
            below > 0 ? (target - DJ_MIN_GAIN) / below : 1);
        for (const [i, value] of bands.entries()) {
            equalizer[start + i] = Math.round((target + (value - mean) * scale) * 1e6) / 1e6;
        }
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

class DjEqResponse {
    constructor(page, nodes, bands, language) {
        this.page = page;
        this.nodes = nodes;
        this.dbNumber = new Intl.NumberFormat(language, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
        this.hzNumber = new Intl.NumberFormat(language, { maximumFractionDigits: 2 });
        // Three decades, equal spacing per octave. Precompute once per console.
        // Include band centers explicitly so a deep, narrow cut isn't skipped.
        const frequencies = Array.from({ length: 301 }, (_, i) => 20 * 10 ** (i / 100));
        this.points = [...frequencies, ...DJ_EQ_HZ].sort((a, b) => a - b).map(hz => ({
            x: Number((100 * Math.log10(hz / 20)).toFixed(3)), weights: djEqWeights(hz),
        }));
        const chart = nodes["eq-chart"];
        chart.addEventListener("pointermove", event => {
            const rect = chart.getBoundingClientRect();
            if (rect.width) this.inspect(20 * 1000 ** djClamp((event.clientX - rect.left) / rect.width, 0, 1));
        });
        for (const type of ["pointerleave", "pointercancel"]) chart.addEventListener(type, () => this.inspect(null));
        for (const [i, band] of bands.entries()) {
            for (const type of ["focus", "input"]) band.addEventListener(type, () => this.inspect(DJ_EQ_HZ[i]));
            band.addEventListener("blur", () => this.inspect(null));
        }
    }

    db(value) {
        const rounded = Math.round(value * 10) / 10 || 0;
        return (rounded > 0 ? "+" : "") + this.dbNumber.format(rounded) + " dB";
    }

    inspect(hz) {
        this.hz = hz;
        if (!this.gains) return;
        const cursor = this.nodes["eq-cursor"];
        cursor.hidden = !hz;
        let text = this.summary;
        if (hz) {
            const db = djEqDb(this.gains, djEqWeights(hz));
            const label = hz >= 1000 ? this.hzNumber.format(hz / 1000) + " kHz" : Math.round(hz) + " Hz";
            text = label + " · " + this.db(db);
            cursor.style.setProperty("--dj-eq-x", Math.log10(hz / 20) / 3 * 100 + "%");
            cursor.style.setProperty("--dj-eq-y", this.y(db) + "%");
        }
        this.nodes["eq-readout"].textContent = text;
    }

    y(db) {
        return djClamp(50 - db * 50 / this.limit, 0, 100);
    }

    update(gains) {
        if (this.gains && gains.every((gain, i) => gain === this.gains[i])) return;
        this.gains = gains.slice();
        const levels = this.points.map(({ weights }) => djEqDb(gains, weights));
        const high = Math.max(...levels), low = Math.min(...levels);
        this.limit = Math.max(high, -low) <= 8 ? 8 : 20;
        const line = levels.map((db, i) => (i ? "L" : "M") + this.points[i].x + " " + Number(this.y(db).toFixed(2))).join("");
        this.nodes["eq-line"].setAttribute("d", line);
        this.nodes["eq-area"].setAttribute("d", line + "V100H0Z");
        this.nodes["eq-upper"].textContent = "+" + this.limit;
        this.nodes["eq-lower"].textContent = (low < -this.limit ? "≤" : "") + "−" + this.limit;
        this.nodes["eq-hot"].hidden = high < 0.1;
        // The sampled graph cannot resolve the depth of a sub-pixel notch.
        const lower = low < -this.limit ? "≤−" + this.limit + " dB" : this.db(low);
        this.summary = low === high ? this.db(high) : lower + " … " + this.db(high);
        this.inspect(this.hz);
        this.page.dispatchEvent(new CustomEvent("dj-eq-preview", { detail: gains.slice() }));
    }
}

function djFiniteTrack(track) {
    return Boolean(track && !track.isStream && Number.isFinite(track.length) && track.length > 0);
}

function djSeekable(track) {
    return djFiniteTrack(track) && track.isSeekable !== false;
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
        this.lastMotion = event.timeStamp;
        this.velocity = 0;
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
        if (previous === null || this.lastAngle === null) {
            this.velocity = 0;
            this.lastMotion = event.timeStamp;
            return;
        }
        const delta = (this.lastAngle - previous + 540) % 360 - 180;
        this.rotation += delta;
        this.position = djClamp(this.position + delta / 360 * DJ_MILLISECONDS_PER_TURN, 0, this.length - 1);
        if (Math.abs(delta) < 0.15 || !Number.isFinite(event.timeStamp)) return;
        this.velocity = delta / Math.max(4, event.timeStamp - this.lastMotion);
        this.lastMotion = event.timeStamp;
        return true;
    }

    velocityAt(time) {
        return this.velocity * djClamp(1 - (time - this.lastMotion - 35) / 55, 0, 1);
    }
}

function djNextTrack({ queue, currentQueuePosition, repeat }) {
    return repeat === "track" ? undefined : queue?.[currentQueuePosition + 1];
}

function djEffectChange(tag, active) {
    return tag === "none" ? { type: "resetEffects" } : { type: active ? "remove" : "add", tag };
}

function djEffectOrder(tags) {
    return DJ_EFFECTS.filter(tag => tags.includes(tag))
        .concat(tags.filter(tag => !DJ_EFFECTS.includes(tag)));
}

function djEffectTime(value) {
    return /^\d+$/.test(value) && Number(value) <= DJ_EFFECT_FADE_MAX && Number(value) % 10 === 0
        ? Number(value) : null;
}

// The mixer applies cos/sin amplitude gains. Plot their squared values
// (relative power), so a 50/50 mix meets in the middle with horizontal ends.
function djMixPower(progress) {
    return Math.sin(progress * Math.PI / 2) ** 2;
}

function djTransitionEnvelope(width, height, mode, outMs, inMs) {
    const top = 7, bottom = height - top, range = bottom - top;
    const round = n => Math.round(n * 100) / 100;
    const full = `M0 ${top} H${width}`;
    const plot = { width, height, top, bottom, outMs, inMs, mode };
    if (mode === "single") return { ...plot, outgoing: full, incoming: "", guides: "" };
    if (mode === "cut") {
        // A straight cut has no shared time. Break the line at the boundary.
        const mid = width / 2;
        return { ...plot, outgoing: `M0 ${top} H${mid - 4}`, incoming: `M${mid + 4} ${top} H${width}`,
            guides: `M${mid} 0 V${height}`, durationMs: 0 };
    }
    const mix = mode === "mix";
    const durationMs = mix ? outMs : outMs + inMs;
    const scale = width / (durationMs + 2 * DJ_GRAPH_CONTEXT_MS);
    const start = DJ_GRAPH_CONTEXT_MS * scale;
    const split = start + outMs * scale;
    const end = width - start;
    let outgoing = `M0 ${top} H${round(start)}`;
    let incoming = `M${round(mix ? start : split)} ${bottom}`;
    if (mix) {
        // Cubic Hermite segments use the analytic slope of sin² at each
        // endpoint. Recalculate both paths in CSS pixels on every resize.
        const segments = 8;
        const span = (end - start) / segments;
        const slope = t => Math.PI / 2 * Math.sin(Math.PI * t);
        for (let i = 0; i < segments; i++) {
            const a = i / segments, b = (i + 1) / segments;
            const y1 = djMixPower(a) + slope(a) / (3 * segments);
            const y2 = djMixPower(b) - slope(b) / (3 * segments);
            const cubic = (base, delta) => ` C${round(start + span * (i + 1/3))} ${round(base + delta * y1)}`
                + ` ${round(start + span * (i + 2/3))} ${round(base + delta * y2)}`
                + ` ${round(start + span * (i + 1))} ${round(base + delta * djMixPower(b))}`;
            outgoing += cubic(top, range);
            incoming += cubic(bottom, -range);
        }
    } else {
        // The legacy node only changes one track's volume at a time.
        outgoing += ` L${round(split)} ${bottom}`;
        incoming += ` L${round(end)} ${top}`;
    }
    return {
        ...plot, start, split, end, durationMs, outgoing, incoming: incoming + ` H${width}`,
        guides: `M${round(start)} 0 V${height} M${round(end)} 0 V${height}`,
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
        this.response = new DjEqResponse(page, this.nodes, this.bands, language);
        this.gainNumber = new Intl.NumberFormat(language, { maximumFractionDigits: 2 });
        this.tempoNumber = new Intl.NumberFormat(language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
        this.durationNumber = new Intl.NumberFormat(language, { maximumFractionDigits: 2 });
        this.effectTimeNumber = new Intl.NumberFormat(language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
        this.cues = new DjCues();
        this.writes = new DjWrites(message => this.player.send(message), () => this.render(), reference => {
            this.showIssue(`${localeTexts.dj.timeout} DJ_UPDATE_TIMEOUT · ${reference}`);
        }, () => this.canControl);
        this.bind();
        this.reset();
        if (typeof ResizeObserver !== "undefined") {
            this.chartResize = new ResizeObserver(([entry]) => {
                if (entry.contentRect.width > 0 && !this.nodes.graph.hidden) this.renderTransition();
            });
            this.chartResize.observe(this.nodes.envelope);
        }
    }

    reset() {
        this.ready = false;
        this.vinyl = false;
        this.playbackIdle = false;
        this.currentEndMs = 0;
        this.playbackTempo = 1;
        this.playbackToken = null;
        this.playbackTrack = null;
        this.mixer = new DjMixer();
        this.eqShapes = [];
        this.transition = { enabled: false, duration: 4, active: false };
        this.transitionPair = null;
        this.crossfadeCapability = false;
        this.previewGain = null;
        this.previewDuration = null;
        this.cancelDeck();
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
        return this.ready && !this.playbackIdle ? this.player.currentTrack : null;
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
        if (this.gesture) this.cancelDeck();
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
        if (!canControl || trackChanged || !djSeekable(track)) {
            this.cancelDeck();
            this.clearSeek();
        }
        if (trackChanged) this.scrubRotation = 0;
        this.playback = playback;
        this.cues.updateTrack(track, playbackId);
    }

    receive(data) {
        if (data.op === "initPlayer") {
            this.ready = Boolean(data.mixer && data.transition);
            this.vinyl = data.vinyl === true;
            if (!this.ready) this.reset();
        }
        if (data.op === "initPlayer" || data.op === "trackUpdate") {
            this.currentEndMs = data.currentEndMs ?? 0;
            this.playbackIdle = data.op === "initPlayer" ? data.isPlaying === false : data.trackId === null;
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
        if (data.op === "initPlayer" || data.mixer || Number.isFinite(data.playbackTempo)) {
            this.playbackTempo = data.playbackTempo ?? this.mixer.speed;
        }
        if (data.op === "initPlayer" || typeof data.capabilities?.crossfade === "boolean") {
            this.crossfadeCapability = data.capabilities?.crossfade === true;
        }
        if (data.transition) {
            this.transition = data.transition;
            if (data.transition.active) {
                this.previewDuration = null;
                this.phaseStart = performance.now() - (data.transition.elapsedMs || 0);
            }
        }
        this.syncPlayback();
        if (data.op === "updateFilter") {
            const ownEvent = String(data.requesterId) === this.page.dataset.djUser;
            if (data.requesterId == null || ownEvent) this.writes.accept(data);
        }
        if (data.op === "updatePosition" && data.position === this.seekTarget) this.clearSeek();
        if (data.op === "updatePosition" && this.gesture?.vinyl) this.cancelDeck();
        if (data.op === "errorMsg" && this.gesture?.vinyl
                && /DJ_SCRATCH_(?:UNAVAILABLE|BUSY|RENDER_FAILED)|DJ_PERMISSION_DENIED/.test(data.msg)) {
            this.cancelDeck(false);
        }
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
        // Mutually exclusive presets share a single DSP ramp.
        const replacing = type === "add" && this.player.filters?.some(effect => effect.tag === DJ_ALTERNATIVE[tag]);
        const fadeMs = replacing ? Math.max(this.effectFadeMs, this.effectExitMs)
            : type === "add" ? this.effectFadeMs : this.effectExitMs;
        this.submit(type, { ...fields, fadeMs });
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
            } else if (djPart === "reset-eq") {
                this.previewGain = null;
                this.eqShapes = [];
                this.submit("mixer", { equalizer: Array(15).fill(0) });
            } else if (djPart === "switch-mode") {
                this.showPads(this.nodes["pads-panel"].hidden);
            } else if (djPart === "graph-toggle") {
                this.showGraph(this.nodes.graph.hidden);
            } else if (djPart === "transition-now" && this.canTransition()) {
                if (this.nodes.graph.hidden) this.showGraph(true);
                this.submit("transitionNow", { playbackId: this.playbackId });
            }
        });

        for (const [controls, selector] of [[this.bands, "band"], [this.knobs, "group"]]) {
            for (const control of controls) {
                const index = Number(control.dataset.djBand ?? control.dataset.djKnob);
                const update = (commit = false) => {
                    const value = Number(control.value);
                    const mixer = this.mixerDraft;
                    if (selector === "group") return this.adjustGroup(mixer, index, value, commit);
                    if (commit && this.eqShapes) this.eqShapes[Math.floor(index / 5)] = null;
                    return mixer.changeBand(index, djSliderToGain(value));
                };
                control.addEventListener("input", () => {
                    this.previewGain = update();
                    this.renderEq();
                });
                control.addEventListener("pointercancel", () => {
                    if (this.previewGain) {
                        this.previewGain = null;
                        this.renderEq();
                    }
                });
                control.addEventListener("change", () => {
                    const equalizer = update(true);
                    this.previewGain = null;
                    this.submit("mixer", { equalizer });
                });
            }
        }

        this.bindMixerDrag(this.nodes.speed, "speed");
        this.bindMixerDrag(this.nodes.pitch, "pitch");
        for (const [index, knob] of this.knobs.entries()) this.bindMixerDrag(knob, "equalizer", index);

        this.nodes["eq-mode"].addEventListener("change", event => {
            const knobs = event.target.value === "knobs";
            if (!knobs && this.mixerDrag?.field === "equalizer") {
                this.releaseMixerDrag();
                this.renderEq();
            }
            this.nodes.bands.hidden = knobs;
            this.nodes.knobs.hidden = !knobs;
        });
        this.nodes["eq-preset"].addEventListener("change", event => {
            const equalizer = this.mixerDraft.applyPreset(event.target.value);
            if (!equalizer) return;
            this.eqShapes = [];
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
        this.nodes.duration.addEventListener("pointercancel", () => {
            this.previewDuration = null;
            this.renderTransition();
        });
        this.nodes.duration.addEventListener("change", event => {
            this.previewDuration = null;
            if (this.transition.active) return;
            this.submit("transition", { enabled: this.transitionDraft.enabled, duration: Number(event.target.value) });
        });

        this.bindEffectFade();
        this.bindDeck();
    }

    get canDragMixer() {
        return this.canControl && !this.page.classList.contains("is-dj-editing");
    }

    releaseMixerDrag() {
        const drag = this.mixerDrag;
        this.mixerDrag = null;
        drag.control.classList.toggle("is-dj-adjusting", false);
        if (drag.control.hasPointerCapture(drag.id)) drag.control.releasePointerCapture(drag.id);
        return drag;
    }

    bindMixerDrag(control, field, index) {
        const knob = field === "equalizer";
        const render = () => knob ? this.renderEq() : this.renderTuning();
        const ownsPointer = event => this.mixerDrag?.control === control && this.mixerDrag.id === event.pointerId;
        const cancel = () => {
            this.releaseMixerDrag();
            render();
        };
        const read = mixer => field === "speed" ? Math.round(mixer.speed * 100) : mixer.semitones;
        const commit = value => {
            const mixer = this.mixerDraft;
            if (!knob) {
                const next = mixer.step(field, value - read(mixer));
                if (next !== mixer[field]) return this.submit("mixer", { [field]: next });
            } else {
                const equalizer = this.adjustGroup(mixer, index, value, true);
                if (equalizer.some((gain, band) => gain !== mixer.equalizer[band])) {
                    return this.submit("mixer", { equalizer });
                }
            }
            render();
        };
        const move = event => {
            if (this.mixerDrag.turn) {
                for (const sample of event.getCoalescedEvents?.() ?? []) this.mixerDrag.move(sample);
            }
            this.mixerDrag.move(event);
        };

        control.addEventListener("pointerdown", event => {
            if (event.button !== 0 || !event.isPrimary) return;
            if (!this.canDragMixer || this.mixerDrag) {
                if (knob) event.preventDefault();
                return;
            }
            event.preventDefault();
            control.focus({ preventScroll: true });
            control.setPointerCapture(event.pointerId);
            const mixer = this.mixerDraft;
            const start = knob ? djGainToSlider(mixer.groupGain(index)) : read(mixer);
            this.mixerDrag = new DjMixerGesture(event, control, field, index, start);
            control.classList.toggle("is-dj-adjusting", true);
        });
        control.addEventListener("pointermove", event => {
            if (!ownsPointer(event)) return;
            if (!this.canDragMixer) return cancel();
            const before = this.mixerDrag.value;
            move(event);
            if (before !== this.mixerDrag.value) render();
        });
        control.addEventListener("pointerup", event => {
            if (!ownsPointer(event)) return;
            if (!this.canDragMixer) return cancel();
            move(event);
            const { value, start } = this.releaseMixerDrag();
            if (value !== start) commit(value);
            else render();
        });
        for (const type of ["pointercancel", "lostpointercapture"]) {
            control.addEventListener(type, event => {
                if (ownsPointer(event)) cancel();
            });
        }
        control.addEventListener("blur", () => {
            if (this.mixerDrag?.control === control) cancel();
        });
        control.addEventListener("keydown", event => {
            if (event.key === "Escape" && this.mixerDrag?.control === control) {
                event.preventDefault();
                event.stopPropagation();
                return cancel();
            }
            if (knob || !this.canControl || this.mixerDrag || event.altKey || event.ctrlKey || event.metaKey) return;
            const current = read(this.mixerDraft);
            const { min, max } = DJ_MIXER_RANGES[field];
            const values = { ArrowRight: current + 1, ArrowUp: current + 1,
                ArrowLeft: current - 1, ArrowDown: current - 1, Home: min, End: max };
            if (!Object.hasOwn(values, event.key)) return;
            event.preventDefault();
            event.stopPropagation();
            commit(djClamp(values[event.key], min, max));
        });
    }

    bindEffectFade() {
        const user = this.page.dataset?.djUser;
        const key = user ? `vocard.dj.effectFade.${user}` : null;
        const initial = (key ? djEffectTime(preferences.getItem(key)) : null) ?? 1000;
        for (const [part, field] of [["effect-fade-time", "effectFadeMs"], ["effect-exit-time", "effectExitMs"]]) {
            const range = this.nodes[part];
            const output = this.nodes[`${part}-value`];
            const name = key && `${key}.${part}`;
            this[field] = (name ? djEffectTime(preferences.getItem(name)) : null) ?? initial;
            const render = milliseconds => {
                const text = `${this.effectTimeNumber.format(milliseconds / 1000)} s`;
                range.value = String(milliseconds);
                range.style.setProperty("--dj-range-fill", `${100 * milliseconds / DJ_EFFECT_FADE_MAX}%`);
                range.setAttribute("aria-valuetext", milliseconds ? text : `${text} · ${localeTexts.dj.effectImmediate}`);
                output.textContent = text;
            };
            const preview = () => render(djEffectTime(range.value) ?? this[field]);
            render(this[field]);
            range.addEventListener("input", preview);
            range.addEventListener("pointercancel", () => render(this[field]));
            range.addEventListener("change", () => {
                this[field] = djEffectTime(range.value) ?? this[field];
                render(this[field]);
                if (name) preferences.setItem(name, range.value);
            });
        }
    }

    sendVinyl(gesture, time) {
        if (this.gesture !== gesture) return;
        if (!this.canSeek || gesture.playback !== this.playbackId || this.player.isPaused || this.transition?.active) {
            this.cancelDeck();
            return this.renderPosition();
        }
        // One revolution at 33 1/3 RPM corresponds to 1800 ms of audio.
        const rate = Math.round(djClamp(gesture.velocityAt(time) * 5, -3, 3) * 100) / 100 || 0;
        // Update moving hands at most once per two audio frames. Refresh a held rate before expiry.
        const sentAt = this.nodes.record.ownerDocument.defaultView.performance.now();
        if (gesture.sentAt == null || (rate !== 0 && gesture.rate === 0 && !gesture.started)
                || sentAt - gesture.sentAt >= (rate === gesture.rate ? 125 : 40)) {
            if (rate !== 0) gesture.started = true;
            gesture.sentAt = sentAt;
            gesture.rate = rate;
            this.player.send({ op: "updateScratch", playbackId: gesture.playback, rate, release: false });
        }
        if (gesture.frame == null) {
            const view = this.nodes.record.ownerDocument.defaultView;
            gesture.frame = view.requestAnimationFrame(now => {
                gesture.frame = null;
                this.sendVinyl(gesture, now);
            });
        }
    }

    releaseVinyl(gesture, notify = true) {
        if (!gesture?.vinyl || gesture.sentAt == null) return;
        if (gesture.frame != null) this.nodes.record.ownerDocument.defaultView.cancelAnimationFrame(gesture.frame);
        if (notify && this.player.isConnected && this.canControl && gesture.playback === this.playbackId) {
            this.player.send({ op: "updateScratch", playbackId: gesture.playback, rate: 0, release: true });
        }
    }

    bindDeck() {
        const record = this.nodes.record;
        const ownerDocument = record.ownerDocument;
        const view = ownerDocument?.defaultView;
        const isCurrent = gesture => this.canSeek && gesture.playback === (this.playbackId ?? this.currentTrack);
        const cancel = () => {
            if (!this.gesture && this.coastFrame == null) return this.scratch?.stop();
            this.cancelDeck();
            this.renderPosition();
        };
        if (typeof DjScratch !== "undefined") {
            this.scratch = new DjScratch((code, reference) => {
                this.showIssue(`${localeTexts.dj.scratchUnavailable} ${code} · ${reference}`);
            });
        }
        ownerDocument?.getElementById?.("menu-dj-page")?.addEventListener("click", () => {
            // The browser may require this click even if the initial player state is still in flight.
            if (!this.vinyl) this.scratch?.prepare();
        });
        this.player.volumeBar?.on("input", () => this.updateScratchVolume());
        view?.addEventListener("blur", cancel);
        view?.addEventListener("pagehide", cancel);
        this.page?.addEventListener("dj-leave", cancel);
        ownerDocument?.addEventListener("visibilitychange", () => {
            if (ownerDocument.hidden) cancel();
        });
        record.addEventListener("dragstart", event => event.preventDefault());
        record.addEventListener("pointerdown", event => {
            if (event.button !== 0 || !event.isPrimary || !this.canSeek || this.gesture) return;
            const bounds = record.getBoundingClientRect();
            if (!bounds.width) return;
            this.scratch?.stop();
            this.stopDeckCoast();
            record.focus({ preventScroll: true });
            record.setPointerCapture(event.pointerId);
            this.gesture = new DjScrubGesture(event, bounds, this.playbackId ?? this.currentTrack,
                this.deckPosition, this.currentTrack.length);
            this.gesture.vinyl = Boolean(!this.gesture.label && this.vinyl && this.playbackId && !this.player.isPaused
                && !this.transition?.active && Number(this.player.volumeBar?.val() ?? this.player.volume) > 0);
            this.renderPosition();
            if (this.gesture.vinyl) this.sendVinyl(this.gesture, event.timeStamp);
            else if (!this.gesture.label && !this.vinyl) this.scratch?.prepare();
        });
        record.addEventListener("pointermove", event => {
            const gesture = this.gesture;
            if (gesture?.id !== event.pointerId) return;
            if (!isCurrent(gesture)) return cancel();
            let moved = false;
            if (!gesture.label) {
                for (const sample of event.getCoalescedEvents?.() ?? []) moved = gesture.move(sample) || moved;
            }
            moved = gesture.move(event) || moved;
            this.renderPosition();
            if (moved && gesture.vinyl) this.sendVinyl(gesture, event.timeStamp);
            else if (moved && !this.vinyl) this.scratch?.move(gesture.velocityAt(event.timeStamp));
        });
        record.addEventListener("pointerup", event => {
            const gesture = this.gesture;
            if (gesture?.id !== event.pointerId) return;
            this.gesture = null;
            this.releaseVinyl(gesture);
            if (!isCurrent(gesture)) {
                this.scratch?.stop();
                return this.renderPosition();
            }
            const moved = gesture.move(event);
            const velocity = gesture.velocityAt(event.timeStamp);
            this.scrubRotation = ((this.scrubRotation ?? 0) + gesture.rotation) % 360;
            if (!this.vinyl && !gesture.label && event.pointerType !== "mouse" && view) {
                // Touch may unlock audio on release. Keep its final motion only while fresh.
                const releasedAt = view.performance.now();
                this.scratch?.release(velocity, moved, () => {
                    const elapsed = view.performance.now() - releasedAt;
                    return elapsed <= 65 && !ownerDocument.hidden && isCurrent(gesture)
                        && gesture.velocityAt(event.timeStamp + elapsed) !== 0;
                });
            } else {
                this.scratch?.stop();
            }
            if (!gesture.label) this.coastDeck(velocity);
            if (!gesture.vinyl && Math.round(gesture.position) !== Math.round(gesture.startPosition)) {
                return this.seek(Math.round(gesture.position));
            }
            this.renderPosition();
        });
        for (const type of ["pointercancel", "lostpointercapture"]) {
            record.addEventListener(type, event => {
                if (this.gesture?.id === event.pointerId) cancel();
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

    updateScratchVolume() {
        const volume = Number(this.player.volumeBar?.val() ?? this.player.volume);
        if (this.gesture?.vinyl && volume === 0) this.cancelDeck();
        this.scratch?.setVolume(volume);
    }

    cancelDeck(notify = true) {
        const gesture = this.gesture;
        this.gesture = null;
        this.releaseVinyl(gesture, notify);
        this.scratch?.stop();
        this.stopDeckCoast();
        if (gesture && this.nodes.record.hasPointerCapture?.(gesture.id)) {
            this.nodes.record.releasePointerCapture(gesture.id);
        }
    }

    stopDeckCoast() {
        if (this.coastFrame == null) return;
        this.nodes.record.ownerDocument.defaultView.cancelAnimationFrame(this.coastFrame);
        this.coastFrame = null;
    }

    coastDeck(velocity) {
        if (!Number.isFinite(velocity) || Math.abs(velocity) < 0.025) return;
        const record = this.nodes.record;
        const view = record.ownerDocument?.defaultView;
        if (!view) return;
        const reducedMotion = view.matchMedia("(prefers-reduced-motion: reduce)");
        if (reducedMotion.matches) return;
        const start = view.performance.now();
        const rotation = this.scrubRotation;
        const distance = djClamp(velocity * 85, -23, 23);
        const advance = time => {
            const progress = djClamp((time - start) / 215, 0, 1);
            if (!reducedMotion.matches) this.scrubRotation = rotation + distance * (1 - (1 - progress) ** 3);
            if (progress === 1 || reducedMotion.matches) {
                this.scrubRotation %= 360;
                this.coastFrame = null;
                this.renderPosition();
                return;
            }
            record.style.setProperty("--dj-scrub", `${this.scrubRotation}deg`);
            this.coastFrame = view.requestAnimationFrame(advance);
        };
        this.coastFrame = view.requestAnimationFrame(advance);
    }

    showPads(show) {
        this.nodes["switch-mode"].setAttribute("aria-pressed", String(show));
        this.nodes.effects.hidden = show;
        this.nodes["effects-title"].hidden = show;
        this.nodes["effects-fade"].hidden = show;
        this.nodes["pads-panel"].hidden = !show;
        this.nodes["pads-title"].hidden = !show;
        this.renderEffects();
    }

    showGraph(show) {
        this.nodes["graph-toggle"].setAttribute("aria-expanded", String(show));
        this.nodes.graph.closest("[data-dj-block]").classList.toggle("is-expanded", show);
        this.nodes.graph.hidden = !show;
        this.renderTransition();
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
        this.updateScratchVolume();
        const length = this.currentTrack?.length || 0;
        const preview = this.gesture?.vinyl ? undefined : this.gesture?.position;
        const position = Math.round(djClamp(preview ?? this.deckPosition, 0, length));
        const text = msToReadableTime(position);
        const max = String(Math.floor(length / 1000));
        const spinning = Boolean(this.currentTrack && this.player.isConnected && !this.player.isPaused
            && !this.gesture && this.coastFrame == null);
        this.nodes.record.setAttribute("data-dj-spinning", String(spinning));
        this.nodes.record.setAttribute("aria-valuemax", max);
        this.nodes.record.setAttribute("aria-valuenow", String(Math.floor(position / 1000)));
        this.nodes.record.setAttribute("aria-valuetext", text);
        const rotation = (this.scrubRotation ?? 0) + (this.gesture?.rotation ?? 0);
        this.nodes.record.style.setProperty("--dj-scrub", `${rotation}deg`);
        const vinyl = this.gesture?.vinyl;
        this.nodes["scrub-time"].hidden = !vinyl && preview === undefined;
        this.nodes["scrub-time"].textContent = vinyl ? "Scratch" : text;
    }

    renderTuning() {
        if (this.mixerDrag && !this.canDragMixer) this.releaseMixerDrag();
        const saved = this.mixerDraft;
        const drag = this.mixerDrag;
        const speed = drag?.field === "speed" ? drag.value / 100 : saved.speed;
        const pitch = drag?.field === "pitch" ? drag.value : saved.semitones;
        for (const [field, value, text] of [
            ["speed", speed, `${this.tempoNumber.format(speed)}×`],
            ["pitch", pitch, `${pitch > 0 ? "+" : ""}${pitch} ${localeTexts.dj.semitones}`],
        ]) {
            const control = this.nodes[field];
            control.textContent = text;
            control.setAttribute("aria-valuenow", String(value));
            control.setAttribute("aria-valuetext", text);
            control.setAttribute("aria-disabled", String(!this.canControl));
            control.tabIndex = this.canControl ? 0 : -1;
        }
        const mixer = drag && drag.field !== "equalizer"
            ? new DjMixer({ ...saved, speed, pitch: 2 ** (pitch / 12) }) : saved;
        for (const button of this.steps) {
            const field = button.dataset.djField;
            button.disabled = !this.canControl || mixer.step(field, Number(button.dataset.djStep)) === mixer[field];
        }
    }

    renderEffects() {
        const all = this.ready ? this.player.availableFilters.map(({ tag }) => tag) : DJ_EFFECTS;
        const active = this.player.filters;
        const change = this.writes.effectChange;
        const previous = this.activeEffectTags;
        this.activeEffectTags = new Set(active.map(effect => effect.tag));
        this.renderEffectList(this.nodes.effects, ["none", ...djEffectOrder(all)], previous, change);
    }

    renderEffectList(list, tags, previous, change) {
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
                label.textContent = tag === "none" ? "OFF" : capitalize(effect.text);
                const shortName = list.dataset.djLowpassLabel;
                if (tag === "lowpass" && shortName && shortName !== label.textContent) {
                    button.title = label.textContent;
                    label.textContent = shortName;
                    button.setAttribute("aria-label", `${shortName} · ${button.title}`);
                }
                button.type = "button";
                button.dataset.djEffect = tag;
                if (tag === "none") button.setAttribute("aria-label", `OFF · ${list.dataset.djOffLabel}`);
                button.append(icon, label);
                return button;
            }));
        }
        for (const button of list.children) {
            const tag = button.dataset.djEffect;
            const off = tag === "none";
            const pressed = off ? this.activeEffectTags.size === 0 : this.activeEffectTags.has(tag);
            const old = button.getAttribute("aria-pressed");
            if (!off && old !== null && old !== String(pressed)) {
                const replacing = (pressed ? previous : this.activeEffectTags)?.has(DJ_ALTERNATIVE[tag]);
                const duration = replacing ? Math.max(this.effectFadeMs, this.effectExitMs)
                    : pressed ? this.effectFadeMs : this.effectExitMs;
                button.style.setProperty("--dj-effect-duration", `${duration}ms`);
            }
            button.setAttribute("aria-pressed", String(pressed));
            const busy = change?.type === "resetEffects" ? off || pressed : change?.tag === tag;
            button.setAttribute("aria-busy", String(busy));
            button.disabled = !this.canControl || Boolean(change) || (off && pressed);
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

    adjustGroup(mixer, index, value, commit = false) {
        // A knob at its limit sends five identical values. Keep its original
        // offsets locally until a band edit, reset or another DJ supersedes it.
        const start = index * 5;
        const shape = this.eqShapes?.[index]?.shape ?? mixer.equalizer.slice(start, start + 5);
        const initial = djGainToSlider(djGroupMean(shape));
        const result = mixer.changeGroup(index, djSliderToGain(value), shape);
        if (value === initial) result.splice(start, 5, ...shape);
        if (commit) {
            this.eqShapes ??= [];
            this.eqShapes[index] = { shape, expected: result.slice(start, start + 5) };
        }
        return result;
    }

    renderEq() {
        const saved = this.mixerDraft;
        this.eqShapes?.forEach((group, i) => {
            if (group && group.expected.some((gain, j) => Math.abs(gain - saved.equalizer[i * 5 + j]) > 1e-6)) {
                this.eqShapes[i] = null;
            }
        });
        const drag = this.mixerDrag;
        const equalizer = drag?.field === "equalizer" && drag.value !== drag.start
            ? this.adjustGroup(saved, drag.index, drag.value) : this.previewGain ?? saved.equalizer;
        const mixer = new DjMixer({ equalizer });
        for (const [controls, gains] of [[this.bands, mixer.equalizer], [this.knobs, this.knobs.map((_, index) => mixer.groupGain(index))]]) {
            for (const [index, input] of controls.entries()) {
                const gain = gains[index];
                const value = djGainToSlider(gain);
                input.value = value;
                input.disabled = !this.canControl;
                const percent = Math.round(gain * 10000) / 100;
                const text = (percent > 0 ? "+" : "") + (this.gainNumber?.format(percent) ?? percent) + "%";
                input.setAttribute("aria-valuetext", text);
                if (input.dataset.djKnob !== undefined) {
                    input.nextElementSibling.style.setProperty("--dj-gain-angle", `${value * 1.35}deg`);
                    input.parentElement.querySelector("output").textContent = text;
                } else {
                    input.style.setProperty("--dj-band-level", `${(value + 100) / 2}%`);
                }
            }
        }
        this.nodes["reset-eq"].disabled = !this.canControl || mixer.equalizer.every(value => value === 0);
        this.response?.update(mixer.equalizer);
        this.nodes["eq-preset"].value = mixer.preset;
        this.nodes["eq-preset"].disabled = !this.canControl;
    }

    canTransition() {
        return !this.transitionReason();
    }

    get crossfade() {
        return (this.transition.crossfade ?? this.crossfadeCapability) === true;
    }

    transitionTrackEligible(track) {
        return this.crossfade ? djSeekable(track) : djFiniteTrack(track);
    }

    pairRestriction(current, next, seconds) {
        if (!this.transitionTrackEligible(next) || next.length <= next.position) return "transitionFinite";
        if (!this.crossfade) return "";
        if (next.startMs > 0 || next.position > 0) return "transitionOffset";
        if (this.currentEndMs > 0 || current?.endMs > 0 || next.endMs > 0) return "transitionClip";
        const tempo = Math.max(1, this.playbackTempo ?? 1);
        return next.length <= seconds * 1000 * tempo + 20 ? "transitionShort" : "";
    }

    transitionReason() {
        if (!this.canControl) return this.ready ? "readOnly" : "connect";
        const { active, phase } = this.transition;
        if (active) {
            if (phase === "preparing") return "transitionPreparing";
            return phase === "mix" ? "transitionMixing" : "transitionRunning";
        }
        if (this.writes.has("transitionNow")) return "transitionStarting";
        if (!this.currentTrack) return "transitionPlay";
        if (!this.transitionTrackEligible(this.currentTrack)) return "transitionLive";
        if (this.player.isPaused) return "transitionResume";
        if (!this.playbackId) return "transitionWaiting";
        if (this.player.repeat === "track") return "transitionRepeat";
        const next = djNextTrack(this.player);
        if (!next) return "transitionQueue";
        return this.pairRestriction(this.currentTrack, next, this.previewDuration ?? this.transitionDraft.duration);
    }

    get graphPhase() {
        const { active, playbackId, phase = "out" } = this.transition;
        if (!active) return "";
        // A start event can arrive before the dashboard's queue update.
        if (playbackId && playbackId !== this.playbackId && (phase === "in" || phase === "starting")) return "handoff";
        return phase;
    }

    graphTracks() {
        const current = this.currentTrack;
        const phase = this.graphPhase;
        const incoming = phase === "in" || phase === "starting";
        if (!this.transition.active) this.transitionPair = null;
        if (this.transitionPair) return this.transitionPair;
        let next = current ? djNextTrack(this.player) : null;
        const { targetTrackId, targetQueuePosition } = this.transition;
        if (this.transition.active && this.crossfade && targetTrackId) {
            const atPosition = this.player.queue[targetQueuePosition - 1];
            if (atPosition?.trackId === targetTrackId) next = atPosition;
            else if (next?.trackId !== targetTrackId) next = this.player.queue.find(track => track.trackId === targetTrackId);
        }
        const pair = incoming && this.transition.active
            ? { current: this.player.queue[this.player.currentQueuePosition - 1], next: current }
            : { current, next };
        if (this.transition.active && pair.current && pair.next) this.transitionPair = pair;
        return pair;
    }

    receiveClock({ playbackId, elapsedMs, stalled }) {
        const state = this.transition;
        if (state.phase !== "mix" || state.playbackId !== playbackId || this.playbackId !== playbackId
                || !Number.isFinite(elapsedMs) || elapsedMs < state.elapsedMs || elapsedMs > state.phaseDurationMs) return;
        this.transition = { ...state, elapsedMs, stalled };
        this.phaseStart = performance.now() - elapsedMs;
        if (!this.nodes.graph.hidden) this.renderPlayhead(this.activeEnvelope);
    }

    renderPlayhead(envelope) {
        this.activeEnvelope = envelope;
        const graph = this.nodes.graph;
        const view = graph.ownerDocument?.defaultView;
        if (this.transitionFrame != null) {
            view.cancelAnimationFrame(this.transitionFrame);
            this.transitionFrame = null;
        }
        const phase = envelope ? this.graphPhase : "";
        if (!phase) {
            delete graph.dataset.phase;
            return;
        }
        graph.dataset.phase = phase;
        if (phase === "preparing") return;
        const { start, split, end, durationMs } = envelope;
        const bounds = {
            mix: [start, end, durationMs],
            out: [start, split, envelope.outMs],
            in: [split, end, envelope.inMs],
        };
        // A legacy handoff stays at silence until the new playback is confirmed.
        const [from, to, milliseconds] = bounds[phase] ?? [split, split, 0];
        const reducedMotion = view?.matchMedia("(prefers-reduced-motion: reduce)");
        // A missing engine update must not animate a stalled mix through to the end.
        const { elapsedMs = 0, clockWindowMs, stalled } = this.transition;
        const limit = phase === "mix" && Number.isFinite(clockWindowMs)
            ? Math.min(milliseconds, elapsedMs + (stalled ? 0 : clockWindowMs)) : milliseconds;
        const frame = time => {
            const elapsed = Math.min(time - this.phaseStart, limit);
            const progress = milliseconds ? djClamp(elapsed / milliseconds, 0, 1) : 1;
            const percent = Math.round((from + (to - from) * progress) / envelope.width * 10000) / 100;
            if (phase === "mix") {
                const y = envelope.top + (envelope.bottom - envelope.top) * djMixPower(progress);
                const ratio = Math.round(y / envelope.height * 10000) / 100;
                graph.style.setProperty("--dj-out-y", `${ratio}%`);
                graph.style.setProperty("--dj-in-y", `${100 - ratio}%`);
            }
            graph.style.setProperty("--dj-playhead", `${percent}%`);
            this.transitionFrame = view && !reducedMotion.matches && elapsed < limit
                ? view.requestAnimationFrame(frame) : null;
        };
        frame(performance.now());
    }

    renderEnvelope(seconds, { current, next }) {
        const text = localeTexts.dj;
        const { active, phaseDurationMs, outDurationMs } = this.transition;
        const phase = this.graphPhase;
        // A confirmed transition can outlast the conditions for starting a new one.
        const finite = active ? djFiniteTrack(current) : this.transitionTrackEligible(current);
        const pair = finite && (active ? Boolean(next) : !this.pairRestriction(current, next, seconds));
        // Manual playback is independent of the automation switch. Never
        // predict an overlap while the engine is still preparing the next track.
        const planned = this.transitionDraft.enabled && !active && Boolean(this.playbackId);
        let mode = "single";
        if (pair) {
            mode = "cut";
            if (this.crossfade && (planned || phase === "mix")) mode = "mix";
            if (!this.crossfade && (planned || active)) mode = "sequential";
        }
        const half = seconds * 500;
        const outMs = this.crossfade
            ? (active && phaseDurationMs > 0 ? phaseDurationMs : seconds * 1000)
            : (active && (outDurationMs || (phase === "out" && phaseDurationMs))) || half;
        const inMs = phase === "in" && phaseDurationMs > 0 ? phaseDurationMs : half;
        const chart = this.nodes.envelope;
        const graph = this.nodes.graph;
        graph.dataset.mode = mode;
        this.nodes["envelope-wrap"].hidden = !finite;
        const width = chart.clientWidth || 800;
        const height = chart.clientHeight || 100;
        const plot = djTransitionEnvelope(width, height, mode, outMs, inMs);
        chart.setAttribute("viewBox", `0 0 ${width} ${height}`);
        this.nodes["plot-guides"].setAttribute("d", plot.guides);
        this.nodes["plot-midline"].setAttribute("d", `M0 ${height/2} H${width}`);
        for (const [key, curve] of [["out", plot.outgoing], ["in", plot.incoming]]) {
            const path = finite ? curve : "";
            this.nodes[`envelope-${key}`].setAttribute("d", path);
            const closeX = key === "out" ? 0 : mode === "cut" ? width / 2 + 4 : plot.start;
            this.nodes[`envelope-${key}-fill`].setAttribute("d", path ? `${path} V${plot.bottom} H${closeX} Z` : "");
        }
        const overlap = mode === "mix";
        const sequential = mode === "sequential";
        this.nodes["graph-axis"].hidden = !finite;
        this.nodes["axis-start"].textContent = pair ? `−${this.durationNumber.format(DJ_GRAPH_CONTEXT_MS / 1000)} s` : msToReadableTime(0);
        this.nodes["axis-end"].textContent = pair
            ? `+${this.durationNumber.format((plot.durationMs + DJ_GRAPH_CONTEXT_MS) / 1000)} s`
            : finite ? msToReadableTime(current.length) : "";
        const note = this.nodes["graph-note"];
        note.hidden = !pair || phase === "preparing";
        note.textContent = !pair ? "" : mode === "cut" ? text.transitionCut
            : sequential ? text.transitionSequential : active ? text.transitionOverlap : text.transitionPreview;
        this.nodes["graph-captions"].hidden = !overlap && !sequential;
        this.nodes["mix-duration"].hidden = !overlap;
        this.nodes["mix-duration"].textContent = overlap ? formatString(text.overlapTime, this.durationNumber.format(outMs / 1000)) : "";
        this.nodes["fade-out"].hidden = !sequential;
        this.nodes["fade-in"].hidden = !sequential;
        if (sequential) {
            this.nodes["fade-out"].textContent = formatString(text.fadeOut, this.durationNumber.format(outMs / 1000));
            this.nodes["fade-in"].textContent = formatString(text.fadeIn, this.durationNumber.format(inMs / 1000));
        }
        this.renderPlayhead(overlap || sequential ? plot : null);
    }

    renderTransition() {
        const { enabled, duration } = this.transitionDraft;
        const seconds = this.previewDuration ?? duration;
        this.nodes["transition-enabled"].checked = enabled;
        this.nodes["transition-enabled"].disabled = !this.canControl;
        if (Number(this.nodes.duration.value) !== seconds) this.nodes.duration.value = String(seconds);
        this.nodes.duration.disabled = !this.canControl || this.transition.active;
        this.nodes.duration.style.setProperty("--dj-range-fill", `${(seconds - 1) * 100 / 11}%`);
        const text = localeTexts.dj;
        const durationText = `${this.durationNumber.format(seconds)} s`;
        this.nodes.duration.setAttribute("aria-label", this.crossfade ? text.overlapDuration : text.transitionDuration);
        this.nodes.duration.setAttribute("aria-valuetext", durationText);
        this.nodes["duration-value"].textContent = durationText;
        const reason = this.transitionReason();
        this.nodes["transition-now"].disabled = Boolean(reason);
        const message = this.canControl ? (reason ? text[reason] : this.crossfade ? "" : text.transitionLegacy) : "";
        const status = this.nodes["transition-status"];
        if (status.textContent !== message) status.textContent = message;
        const pair = this.graphTracks();
        if (this.nodes.graph.hidden) {
            this.renderPlayhead(null);
            return;
        }
        const { current, next } = pair;
        for (const [key, track] of [["current", current], ["next", next]]) {
            this.renderCover(this.nodes[`${key}-cover`], track);
            this.nodes[`${key}-title`].title = track?.title || "";
            this.nodes[`${key}-title`].textContent = track?.title || (key === "next" ? text.noNextTrack : text.noTrack);
        }
        this.renderEnvelope(seconds, pair);
    }
}
