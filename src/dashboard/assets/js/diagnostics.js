const AUDIO_REPORT_URL = "/api/audio-report"
const AUDIO_HISTORY_MS = 60 * 60 * 1000
const AUDIO_LIVE_GAP_MS = 1500
const AUDIO_LIVE_STALE_MS = 2500
// Align engine measurements with the Java window, including Koe counters from the pacer record.
const AUDIO_ENGINE_FIELDS = new Set([
    "opus_fps", "opus_bps", "source_bps", "encode_fps", "encode_ms", "passthrough_fps",
    "buffer_ms", "frame_misses", "max_gap_ms", "peak_opus_encode_ms", "active_players", "voice_players", "interval_ms",
    "koe_poll_ticks", "koe_queue_full_ticks", "koe_transport_blocked_ticks", "koe_dave_blocked_ticks",
    "koe_udp_packets_queued", "koe_udp_queue_rejected", "koe_poll_gap_ms", "koe_poll_to_provide_ms",
    "koe_provide_ms", "koe_write_ms", "koe_ready_to_queue_ms", "koe_ready_to_next_poll_ms",
    "koe_queue_remaining_min", "koe_queue_remaining_max", "koe_deferred_misses", "koe_silence_frames"
])
const AUDIO_EVENT_MS_FIELDS = {
    AUDIO_UDP_GAP: "gap_ms",
    AUDIO_JVM_PAUSE: "pause_ms",
    AUDIO_VOICE_PING: "discord_ping_ms"
}

function addAudioPoint(points, x, value, cadence) {
    const previous = points.at(-1)
    if (previous && previous.y !== null && x - previous.x > cadence) {
        points.push({x: previous.x + cadence, y: null})
    }
    const y = Number.isFinite(value) && value >= 0 ? value : null
    points.push({x, y})
}

function audioSeries(events) {
    const ping = [], udp = []
    for (const row of events) {
        const t = Date.parse(row.time)
        if (!Number.isFinite(t)) continue
        if (["AUDIO_PLAYBACK_STATS", "AUDIO_FRAME_GAP", "AUDIO_VOICE_PING"].includes(row.event)) {
            addAudioPoint(ping, t, row.discord_ping_ms, 90000)
        } else if (row.event === "AUDIO_UDP_WINDOW") {
            addAudioPoint(udp, t, row.quiet_max_ms, 45000)
        }
    }
    return {ping, udp}
}

function audioEngineTimeline(samples, min) {
    const windows = new Map()
    for (const [capturedAt, row] of samples) {
        const age = row.engine_age_ms
        let x = capturedAt
        if (age === undefined) {
            // Older reports may contain engine metrics without their original timestamp.
            if (!Object.keys(row).some(field => AUDIO_ENGINE_FIELDS.has(field))) continue
        } else {
            if (!Number.isInteger(age) || age < 0 || age > AUDIO_LIVE_STALE_MS) continue
            x -= age
        }
        if (x < min) continue
        const previous = windows.get(x)
        if (!previous || (previous.engine_age_ms === undefined && age !== undefined)) windows.set(x, row)
    }
    return [...windows].sort(([a], [b]) => a - b)
}

function audioLivePoints(samples, field, scale, legacy = []) {
    if (!samples.length) return legacy
    // Measurements from older versions are useful before the live timeline starts.
    const points = legacy.filter(point => point.x < samples[0][0])
    for (const [x, row] of samples) {
        const value = row[field]
        addAudioPoint(points, x, Number.isFinite(value) ? value * scale : null, AUDIO_LIVE_GAP_MS)
    }
    return points
}

function audioPlotPoints(points, start, end, width) {
    if (points.length <= width * 2) return points
    const result = []
    const interval = (end - start) / width
    let bucket, first, low, high, last
    function flush() {
        if (!first) return
        // Keep real times and values, including the lowest and highest point per pixel.
        for (const point of [...new Set([first, low, high, last])].sort((a, b) => a.x - b.x)) {
            result.push(point)
        }
        first = null
    }
    for (const point of points) {
        if (point.y === null) {
            flush()
            if (result.at(-1)?.y !== null) result.push(point)
            continue
        }
        const nextBucket = Math.floor((point.x - start) / interval)
        if (bucket !== nextBucket) flush()
        bucket = nextBucket
        if (!first) first = low = high = point
        if (point.y < low.y) low = point
        if (point.y > high.y) high = point
        last = point
    }
    flush()
    return result
}

function audioPointRadius(points) {
    if (points.length <= 60) return 2
    // A one-second spike between missing readings has no line segment to draw.
    let radii
    for (let i = 0; i < points.length; ++i) {
        if (points[i].y !== null && points[i - 1]?.y == null && points[i + 1]?.y == null) {
            radii ??= Array(points.length).fill(0)
            radii[i] = 2
        }
    }
    return radii ?? 0
}

function isAudioAlert(row) {
    return row.early_end || ["AUDIO_FRAME_GAP", "AUDIO_UDP_GAP", "AUDIO_NODE_DISCONNECTED"].includes(row.event)
        || ["stuck", "exception", "loadFailed"].includes(row.reason)
}

function audioPayload(data) {
    const time = Date.parse(data?.generated_at)
    if (!Number.isFinite(time) || !Array.isArray(data.events)) throw new Error("Invalid audio report")
    return time
}

function bindAudioDiagnostics(panel) {
    if (!panel) return
    const get = id => document.getElementById("audio-" + id)
    const page = panel.closest(".sections")
    const msg = audioLabels
    const range = get("range"), status = get("status"), error = get("error")
    const refresh = get("refresh"), download = get("download")
    const results = get("results"), more = get("more"), eventList = get("events")
    const figures = [...results.querySelectorAll("[data-audio-chart]")].map(figure => ({
        canvas: figure.querySelector("canvas"),
        auxiliary: more.contains(figure),
        unit: figure.dataset.unit,
        series: [...figure.querySelectorAll("[data-field]")].map(item => ({
            field: item.dataset.field,
            scale: Number(item.dataset.scale || 1),
            low: item.hasAttribute("data-minimum"),
            label: item.querySelector("dt").textContent,
            output: item.querySelector("dd")
        }))
    }))
    const charts = new Map(), eventNodes = new Map()
    const samples = new Map(), events = new Map(), inFlight = new Map()
    const locale = document.documentElement.lang || undefined
    const shortClock = new Intl.DateTimeFormat(locale, {hour: "2-digit", minute: "2-digit"})
    const clockFields = {hour: "2-digit", minute: "2-digit", second: "2-digit"}
    const clock = new Intl.DateTimeFormat(locale, clockFields)
    const tooltipClock = new Intl.DateTimeFormat(locale, {...clockFields, fractionalSecondDigits: 3})
    const number = new Intl.NumberFormat(locale, {maximumFractionDigits: 3})
    const dashes = [[], [6, 3], [2, 3], [7, 3, 2, 3]]
    let retryTimer, heartbeat, stream, colors, max, errorOwner
    let active = false, denied = false, failures = 0

    const visible = () => panel.open && !document.hidden && page.getClientRects().length > 0
    const text = (element, value) => {
        if (element.textContent !== value) element.textContent = value
    }
    const numberWithUnit = (value, unit) => value == null ? "—" : number.format(value) + (unit ? "\u00a0" + unit : "")

    function setStatus(state) {
        status.dataset.state = state
        text(status, msg[state] ?? "")
    }

    function removeChart(canvas) {
        charts.get(canvas)?.destroy()
        charts.delete(canvas)
    }

    function clear() {
        max = undefined
        samples.clear()
        events.clear()
        eventNodes.clear()
        eventList.replaceChildren()
        setStatus("")
        text(get("updated"), "")
        text(get("playback"), "")
        results.hidden = true
        for (const {canvas, series} of figures) {
            removeChart(canvas)
            for (const {output} of series) text(output, "")
        }
    }

    function apply(data, replace) {
        const generated = audioPayload(data)
        max = replace ? generated : Math.max(max, generated)
        if (replace) {
            samples.clear()
            events.clear()
        }
        for (const row of data.events) {
            const x = Date.parse(row?.time)
            if (!Number.isFinite(x) || x < max - AUDIO_HISTORY_MS || x > max || typeof row.event !== "string") continue
            if (row.event === "AUDIO_LIVE") {
                samples.set(x, row)
            } else {
                // A replay can include rows from the snapshot with a different property order.
                const key = JSON.stringify(row, Object.keys(row).sort())
                events.set(key, {x, row})
            }
        }
        for (const x of samples.keys()) if (x < max - AUDIO_HISTORY_MS) samples.delete(x)
        for (const [key, event] of events) if (event.x < max - AUDIO_HISTORY_MS) events.delete(key)
    }

    function draw(figure, pointsBySeries, min, duration, isLive) {
        const {canvas, series, unit} = figure
        const hasChart = !!window.Chart
        let populated = false
        const datasets = series.map(({label, output, low}, index) => {
            const points = pointsBySeries[index]
            let peak = -Infinity, minimum = Infinity
            for (const {y} of points) {
                if (y === null) continue
                peak = Math.max(peak, y)
                minimum = Math.min(minimum, y)
            }
            const available = peak > -Infinity
            populated ||= available
            const last = points.at(-1)
            const latest = last && (max - last.x <= AUDIO_LIVE_STALE_MS || !isLive) ? last.y : null
            const values = [numberWithUnit(latest, unit)]
            if (available) {
                if (low) values.push(msg.min + " " + numberWithUnit(minimum, unit))
                values.push(msg.max + " " + numberWithUnit(peak, unit))
            }
            text(output, values.join(" · "))
            const width = Math.max(1, canvas.parentElement.clientWidth || 320)
            const data = audioPlotPoints(points, min, max, width)
            return {
                label,
                data,
                borderColor: colors.series[index],
                backgroundColor: colors.series[index],
                borderDash: dashes[index],
                borderWidth: 2,
                pointRadius: audioPointRadius(data),
                pointHoverRadius: 4
            }
        })
        canvas.hidden = !populated || !hasChart
        canvas.nextElementSibling.hidden = !canvas.hidden
        text(canvas.nextElementSibling, populated && !hasChart ? msg.noChart : msg.waiting)
        if (canvas.hidden) {
            removeChart(canvas)
            return
        }
        const scales = {
            x: {
                type: "linear", min, max, grid: {display: false},
                ticks: {color: colors.muted, minRotation: 0, maxRotation: 0, maxTicksLimit: 5,
                    callback: n => (duration <= 5 ? clock : shortClock).format(n)}
            },
            y: {
                beginAtZero: true, grid: {color: colors.grid},
                ticks: {color: colors.muted, maxTicksLimit: 5}
            }
        }
        const chart = charts.get(canvas)
        if (chart) {
            datasets.forEach((dataset, index) => {
                const current = chart.data.datasets[index]
                // Chart.js caches a shared point style on dense datasets. A change
                // between hidden, visible and per-point radii needs a new controller.
                if (current.pointRadius === dataset.pointRadius ||
                    (Array.isArray(current.pointRadius) && Array.isArray(dataset.pointRadius))) {
                    Object.assign(current, dataset)
                } else {
                    chart.data.datasets[index] = dataset
                }
            })
            chart.options.scales = scales
            chart.update("none")
            return
        }
        charts.set(canvas, new window.Chart(canvas, {
            type: "line", data: {datasets},
            options: {
                parsing: false, spanGaps: false, animation: false, maintainAspectRatio: false, scales,
                interaction: {mode: "nearest", axis: "x", intersect: false},
                plugins: {legend: {display: false}, tooltip: {callbacks: {
                    title: items => tooltipClock.format(items[0].parsed.x),
                    label: item => item.dataset.label + " · " + numberWithUnit(item.parsed.y, unit)
                }}}
            }
        }))
    }

    function eventMeasurements(row) {
        if (row.event !== "AUDIO_FRAME_GAP") {
            const ms = row[AUDIO_EVENT_MS_FIELDS[row.event]]
            return Number.isFinite(ms) ? [numberWithUnit(ms, "ms")] : []
        }

        const frames = []
        if (Number.isInteger(row.sent)) frames.push(msg.framesSent + " " + number.format(row.sent))
        if (Number.isInteger(row.nulled)) frames.push(msg.framesNulled + " " + number.format(row.nulled))
        if (Number.isInteger(row.deficit)) {
            const label = row.deficit < 0 ? msg.frameExcess : msg.frameDeficit
            frames.push(label + " " + number.format(Math.abs(row.deficit)))
        }
        const measurements = frames.length ? [msg.frameWindow, ...frames] : []
        if (Number.isFinite(row.discord_ping_ms)) {
            measurements.push(msg.voicePing + " " + numberWithUnit(row.discord_ping_ms, "ms"))
        }
        return measurements
    }

    function showEvents(rows) {
        const list = rows.filter(([, {row}]) =>
            !["AUDIO_PLAYBACK_STATS", "AUDIO_UDP_WINDOW", "AUDIO_MEMORY"].includes(row.event) &&
            (row.outcome !== "requested" || row.action === "disconnect")
        ).slice(-50).reverse()
        const retained = new Set(list.map(([key]) => key))
        for (const [key, node] of eventNodes) {
            if (retained.has(key)) continue
            node.remove()
            eventNodes.delete(key)
        }
        get("no-events").hidden = !!list.length
        eventList.hidden = !list.length
        list.forEach(([key, {x, row}], index) => {
            let item = eventNodes.get(key)
            if (!item) {
                item = document.createElement("details")
                const summary = document.createElement("summary")
                const stamp = document.createElement("time")
                stamp.dateTime = row.time
                stamp.textContent = clock.format(x)
                const label = document.createElement("span")
                const action = row.action === "pause" && !row.paused ? "resume" : row.action
                const title = row.early_end ? msg.early : msg[action] || msg[row.reason] || msg[row.event] || row.event
                const empty = action === "disconnect" && row.reason === "empty_channel"
                label.textContent = [title, empty && msg.empty_channel, row.source, msg[row.origin], row.outcome === "failed" && msg.failed,
                    ...eventMeasurements(row)].filter(Boolean).join(" · ")
                if (isAudioAlert(row)) {
                    const flag = document.createElement("span")
                    flag.className = "audio-risk"
                    flag.textContent = msg.interruption
                    label.append(flag)
                }
                const code = document.createElement("pre")
                code.textContent = JSON.stringify(row, null, 2)
                summary.append(stamp, label)
                item.append(summary, code)
                eventNodes.set(key, item)
            }
            const reference = eventList.children[index] ?? null
            if (reference !== item) eventList.insertBefore(item, reference)
        })
    }

    function render() {
        if (max == null) return
        const duration = Number(range.value)
        const min = max - duration * 60000
        const live = [...samples].filter(([x]) => x >= min).sort(([a], [b]) => a - b)
        const engine = audioEngineTimeline(live, min)
        const rows = [...events].filter(([, {x}]) => x >= min).sort(([, a], [, b]) => a.x - b.x)
        const ready = live.length > 0 || rows.length > 0
        const last = live.at(-1)
        const playing = last && max - last[0] <= AUDIO_LIVE_STALE_MS ? last[1].playing : null
        text(get("updated"), ready ? msg.updated + " " + clock.format(max) : msg.empty)
        text(get("playback"), typeof playing === "boolean" ? playing ? msg.playing : msg.idle : "")
        results.hidden = !ready
        const theme = getComputedStyle(panel)
        colors = {
            muted: theme.getPropertyValue("--text-muted").trim(),
            grid: theme.getPropertyValue("--bg-light").trim(),
            series: [1, 2, 3, 4].map(i => theme.getPropertyValue("--audio-series-" + i).trim())
        }
        const legacy = audioSeries(rows.map(([, {row}]) => row))
        for (const figure of figures) {
            if (!ready || (figure.auxiliary && !more.open)) {
                removeChart(figure.canvas)
                continue
            }
            const points = figure.series.map(({field, scale}) => {
                const earlier = field === "discord_ping_ms" ? legacy.ping : field === "quiet_max_ms" ? legacy.udp : []
                return audioLivePoints(AUDIO_ENGINE_FIELDS.has(field) ? engine : live, field, scale, earlier)
            })
            draw(figure, points, min, duration, !!live.length)
        }
        showEvents(rows)
    }

    function stopLive() {
        clearTimeout(heartbeat)
        stream?.close()
        stream = undefined
    }

    function stopRequests() {
        stopLive()
        clearTimeout(retryTimer)
        inFlight.forEach(controller => controller.abort())
        inFlight.clear()
    }

    function clearError(owner) {
        if (owner == null || errorOwner === owner) {
            error.hidden = true
            errorOwner = undefined
        }
    }

    function retry(delay) {
        if (!active || denied) return
        clearTimeout(retryTimer)
        const wait = delay ?? Math.min(30000, 2000 * 2 ** Math.min(failures++, 4))
        retryTimer = setTimeout(() => request(), wait)
    }

    function showError(issue, owner) {
        const file = owner === "download"
        if (issue.status === 401 || issue.status === 403) {
            denied = true
            stopRequests()
            clear()
            download.disabled = refresh.disabled = true
        }
        const message = issue.status === 401 ? msg.signIn : issue.status === 403 ? msg.denied :
            issue.code === "AUDIO_REPORT_ACCESS_UNAVAILABLE" ? msg.access :
            file ? msg.downloadFail : owner === "live" ? msg.liveLost : msg.retry
        const code = issue.code || (file ? "AUDIO_REPORT_DOWNLOAD_FAILED" : "AUDIO_REPORT_FETCH_FAILED")
        text(error, [message, code, issue.reference].filter(Boolean).join(" · "))
        errorOwner = owner
        error.hidden = false
    }

    function connect() {
        if (!window.EventSource) {
            setStatus("polling")
            retry(30000)
            return
        }
        let source
        try {
            source = new window.EventSource(AUDIO_REPORT_URL + "/live")
        } catch {
            showError({code: "AUDIO_REPORT_LIVE_CONNECT_FAILED"}, "live")
            setStatus("reconnecting")
            retry()
            return
        }
        stream = source
        setStatus("connecting")
        function disconnected(issue) {
            if (stream !== source) return
            stopLive()
            showError(issue, "live")
            if (!denied) {
                setStatus("reconnecting")
                retry()
            }
        }
        function expectMessage() {
            clearTimeout(heartbeat)
            heartbeat = setTimeout(() => disconnected({code: "AUDIO_REPORT_LIVE_TIMEOUT"}), 15000)
        }
        source.onerror = () => disconnected({code: "AUDIO_REPORT_LIVE_DISCONNECTED"})
        source.addEventListener("problem", ({data}) => {
            try {
                disconnected(JSON.parse(data) ?? {})
            } catch {
                disconnected({code: "AUDIO_REPORT_LIVE_INVALID"})
            }
        })
        source.onmessage = ({data}) => {
            if (stream !== source) return
            try {
                apply(JSON.parse(data), false)
            } catch {
                disconnected({code: "AUDIO_REPORT_LIVE_INVALID"})
                return
            }
            expectMessage()
            failures = 0
            clearError("live")
            setStatus("live")
            render()
        }
        expectMessage()
    }

    async function request(file = false) {
        const button = file ? download : refresh
        const owner = file ? "download" : "history"
        if (inFlight.has(button) || !visible() || denied) return
        button.disabled = true
        const controller = new AbortController()
        inFlight.set(button, controller)
        const timeout = setTimeout(() => controller.abort(), 15000)
        const current = () => inFlight.get(button) === controller
        if (!file) {
            clearTimeout(retryTimer)
            stopLive()
            setStatus(max == null ? "loading" : "connecting")
        }
        clearError(owner)
        try {
            const response = await fetch(AUDIO_REPORT_URL + (file ? "/download" : ""), {
                cache: "no-store", credentials: "same-origin", signal: controller.signal, redirect: "error"
            })
            if (!response.ok) {
                const details = await response.json().catch(() => ({}))
                throw {status: response.status, code: details?.code, reference: details?.reference}
            }
            if (file) {
                if (!response.headers.get("content-type")?.startsWith("application/x-ndjson")) throw new Error("Invalid audio report type")
                const blob = await response.blob()
                if (!current()) return
                if (!blob.size) {
                    text(error, msg.noFile)
                    errorOwner = owner
                    error.hidden = false
                    return
                }
                const link = document.createElement("a")
                link.href = URL.createObjectURL(blob)
                link.download = "vocard-audio-report.jsonl"
                link.click()
                setTimeout(() => URL.revokeObjectURL(link.href), 30000)
            } else {
                const data = await response.json()
                if (!current()) return
                apply(data, true)
                render()
                connect()
            }
        } catch (issue) {
            if (!current()) return
            showError(issue, owner)
            if (!file && !denied) {
                setStatus("reconnecting")
                retry()
            }
        } finally {
            clearTimeout(timeout)
            if (current()) {
                inFlight.delete(button)
                button.disabled = denied
            }
        }
    }

    function sync() {
        if (visible() === active) return
        active = visible()
        if (active) {
            denied = false
            failures = 0
            download.disabled = refresh.disabled = false
            request()
        } else {
            stopRequests()
            clearError()
            clear()
        }
    }
    panel.addEventListener("toggle", sync)
    document.addEventListener("visibilitychange", sync)
    window.addEventListener("pagehide", () => {
        active = false
        stopRequests()
        clearError()
        clear()
    })
    window.addEventListener("pageshow", sync)
    new MutationObserver(sync).observe(page, {attributes: true, attributeFilter: ["style"]})
    new MutationObserver(render).observe(document.documentElement, {attributes: true, attributeFilter: ["class"]})
    more.addEventListener("toggle", render)
    range.addEventListener("change", render)
    refresh.addEventListener("click", () => request())
    download.addEventListener("click", () => request(true))
    sync()
}

bindAudioDiagnostics(document.getElementById("audio-diagnostics"))
