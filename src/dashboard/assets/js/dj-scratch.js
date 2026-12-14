function djScratchBuffers(context) {
    const sampleRate = 22_050;
    const frames = Math.round(sampleRate * 0.17);
    const forward = context.createBuffer(1, frames, sampleRate);
    const reverse = context.createBuffer(1, frames, sampleRate);
    const samples = forward.getChannelData(0);
    const reversed = reverse.getChannelData(0);
    let phase = 0;
    let noise = 17;
    let previousNoise = 0;

    // Sweep the formants from “ee” through “wa”, with a little surface noise.
    for (let index = 0; index < frames; index++) {
        const progress = index / (frames - 1);
        const vowel = Math.sin(progress * Math.PI / 2) ** 2;
        const fundamental = 151 - 37 * vowel;
        const firstFormant = 270 + 455 * vowel;
        const secondFormant = 2_280 - 1_190 * vowel;
        const envelope = Math.min(1, progress * 24, (1 - progress) * 24) ** 2;
        phase += 2 * Math.PI * fundamental / sampleRate;
        const doubleCosine = 2 * Math.cos(phase);
        let lastSine = 0;
        let sine = Math.sin(phase);
        let sound = 0.23 * sine;
        // Generate the harmonics with a recurrence to avoid a sine per harmonic.
        for (let harmonic = 2; harmonic <= 19; harmonic++) {
            const nextSine = doubleCosine * sine - lastSine;
            lastSine = sine;
            sine = nextSine;
            const frequency = fundamental * harmonic;
            const gain = 0.26 * Math.exp(-(((frequency - firstFormant) / 170) ** 2))
                + 0.14 * Math.exp(-(((frequency - secondFormant) / 235) ** 2));
            sound += gain * sine;
        }
        noise = (Math.imul(noise, 1_664_525) + 1_013_904_223) >>> 0;
        const white = noise / 2 ** 31 - 1;
        samples[index] = Math.tanh(sound + 0.06 * (white - previousNoise)) * envelope;
        previousNoise = white;
        reversed[frames - 1 - index] = samples[index];
    }
    return { forward, reverse };
}

class DjScratch {
    constructor(showIssue) {
        this.showIssue = showIssue;
    }

    get running() {
        return this.context?.state === "running";
    }

    prepare() {
        if (this.failure || this.running) return;
        try {
            if (!this.context) {
                const AudioContext = globalThis.AudioContext ?? globalThis.webkitAudioContext;
                if (!AudioContext) return this.fail("WebAudioUnsupported");
                this.context = new AudioContext();
                this.context.addEventListener("statechange", () => {
                    if (!this.running) this.stopVoice();
                });
                this.output = this.context.createGain();
                this.output.gain.value = this.volume ?? 0;
                this.output.connect(this.context.destination);
            }
            if (this.running) return;
            return this.context.resume().catch(error => {
                // A suspended context can be retried on the next trusted pointer gesture.
                if (error?.name !== "NotAllowedError") this.fail(error?.name);
            });
        } catch (error) {
            this.fail(error?.name);
        }
    }

    fail(reason) {
        if (this.failure) return;
        this.failure = {
            reference: globalThis.crypto?.randomUUID?.() ?? Date.now().toString(36),
            time: new Date().toISOString(), component: "dj-scratch", reason,
        };
        this.stopVoice();
        if (this.attempted || this.pendingRelease?.canPlay()) this.reportFailure();
    }

    reportFailure() {
        if (this.issueReported) return;
        this.issueReported = true;
        const code = "DJ_SCRATCH_AUDIO_UNAVAILABLE";
        if (!this.failureLogged) console.warn(code, this.failure);
        this.failureLogged = true;
        this.showIssue(code, this.failure.reference);
    }

    setVolume(value) {
        const volume = Number.isFinite(value) ? Math.min(1, Math.max(0, value / 100)) : 0;
        if (volume === this.volume) return;
        this.volume = volume;
        if (!volume) this.stop();
        if (!this.output || this.failure) return;
        try {
            this.output.gain.setTargetAtTime(volume, this.context.currentTime, 0.006);
        } catch (error) {
            this.fail(error?.name);
        }
    }

    canSound(velocity) {
        return this.volume && Number.isFinite(velocity) && Math.abs(velocity) >= 0.014;
    }

    release(velocity, moved, canPlay) {
        const shouldSound = !this.issueReported && (this.blocked || (moved && !this.running && !this.voice));
        this.stop();
        if (!shouldSound || !this.canSound(velocity) || !canPlay()) {
            this.prepare();
            return;
        }
        const pending = { canPlay };
        this.pendingRelease = pending;
        const finish = () => {
            if (this.pendingRelease !== pending) return;
            this.pendingRelease = null;
            if (!canPlay() || (!this.running && !this.failure)) return;
            this.move(velocity);
            this.attempted = false;
        };
        const ready = this.prepare();
        if (this.running || !ready) finish();
        else ready.then(finish);
    }

    move(velocity) {
        if (!this.canSound(velocity)) return;
        this.attempted = true;
        if (this.failure) return this.reportFailure();
        this.blocked = !this.running;
        if (this.blocked) return;
        const speed = Math.abs(velocity);
        const now = this.context.currentTime;
        const direction = velocity > 0 ? "forward" : "reverse";
        try {
            if (this.voice?.direction !== direction || this.voice.end <= now) {
                this.stopVoice();
                if (this.failure) return;
                this.buffers ??= djScratchBuffers(this.context);
                const source = this.context.createBufferSource();
                const level = this.context.createGain();
                const voice = { source, level, direction };
                source.buffer = this.buffers[direction];
                source.loop = true;
                level.gain.value = 0;
                source.connect(level);
                level.connect(this.output);
                source.onended = () => {
                    source.disconnect();
                    level.disconnect();
                    if (this.voice === voice) this.voice = null;
                };
                source.start();
                this.voice = voice;
            }
            const { source, level } = this.voice;
            source.playbackRate.setTargetAtTime(Math.min(2.4, 0.65 + speed * 1.15), now, 0.008);
            level.gain.cancelScheduledValues(now);
            level.gain.setTargetAtTime(Math.min(0.52, 0.12 + speed * 1.12), now, 0.008);
            level.gain.setTargetAtTime(0, now + 0.05, 0.013);
            // Each motion sample extends an audio-clock deadline, even if JS stops receiving input.
            this.voice.end = now + 0.13;
            source.stop(this.voice.end);
        } catch (error) {
            this.fail(error?.name);
        }
    }

    stop() {
        this.pendingRelease = null;
        this.blocked = false;
        this.attempted = false;
        this.issueReported = false;
        this.stopVoice();
    }

    stopVoice() {
        if (!this.voice) return;
        const { source, level, end } = this.voice;
        this.voice = null;
        try {
            const now = this.context.currentTime;
            if (!this.running) {
                source.stop(now);
                return;
            }
            level.gain.cancelScheduledValues(now);
            level.gain.setTargetAtTime(0, now, 0.007);
            source.stop(Math.min(end ?? Infinity, now + 0.042));
        } catch (error) {
            source.disconnect();
            level.disconnect();
            this.fail(error?.name);
        }
    }
}
