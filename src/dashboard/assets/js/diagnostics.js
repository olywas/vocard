// Missing measurements must not look like a healthy connection.
function audioSeries(events) {
    const ping = [], udp = []
    function add(series, time, value, cadence) {
        const previous = series[series.length - 1]
        if (previous && previous.y !== null && time - previous.x > cadence) {
            series.push({x: previous.x + cadence, y: null})
        }
        series.push({x: time, y: Number.isFinite(value) && value >= 0 ? value : null})
    }
    for (const row of events) {
        const t = Date.parse(row.time)
        if (!Number.isFinite(t)) continue
        if (["AUDIO_PLAYBACK_STATS", "AUDIO_FRAME_GAP", "AUDIO_VOICE_PING"].includes(row.event)) {
            add(ping, t, row.discord_ping_ms, 90000)
        } else if (row.event === "AUDIO_UDP_WINDOW") {
            add(udp, t, row.quiet_max_ms, 45000)
        }
    }
    return {ping, udp}
}

function bindAudioDiagnostics(panel) {
    if (!panel) return
    const get = id => document.getElementById("audio-" + id)
    const page = panel.closest(".sections")
    const msg = audioLabels
    const range = get("range"), status = get("status"), error = get("error")
    const refresh = get("refresh"), download = get("download")
    const charts = new Map()
    const time = (t, seconds = false) => new Date(t).toLocaleTimeString([], {
        hour: "2-digit", minute: "2-digit", second: seconds ? "2-digit" : undefined
    })
    let timer, snapshot, lastEvents, active = false, denied = false
    const visible = () => panel.open && !document.hidden && page.getClientRects().length > 0
    const aborters = new Set()

    function clear() {
        snapshot = lastEvents = null
        status.textContent = ""
        get("results").hidden = true
        get("events").replaceChildren()
        for (const key of ["ping", "udp"]) get(key + "-summary").textContent = ""
        charts.forEach(chart => chart.destroy())
        charts.clear()
    }

    function draw(key, points, min, max) {
        const canvas = get(key)
        const values = points.filter(p => p.y !== null).map(p => p.y)
        const latest = points[points.length - 1]?.y
        get(key + "-summary").textContent = values.length
            ? (latest == null ? "—" : latest + " ms") + " · " + msg.max + " " + Math.max(...values) + " ms"
            : "—"
        canvas.hidden = !values.length
        canvas.nextElementSibling.hidden = !!values.length
        if (!values.length) {
            charts.get(key)?.destroy()
            charts.delete(key)
            return
        }
        if (!window.Chart) {
            canvas.hidden = true
            canvas.nextElementSibling.textContent = msg.noChart
            canvas.nextElementSibling.hidden = false
            return
        }
        const style = getComputedStyle(panel)
        const muted = style.getPropertyValue("--text-muted").trim()
        const accent = style.getPropertyValue("--primary").trim()
        const dataset = {
            data: points, borderColor: accent, backgroundColor: accent,
            borderWidth: 2, pointRadius: 2, pointHoverRadius: 4, spanGaps: false
        }
        const scales = {
            x: { type: "linear", min, max, grid: {display: false},
                ticks: {color: muted, maxRotation: 0, maxTicksLimit: 5, callback: n => time(n)} },
            y: { beginAtZero: true, suggestedMax: 10, grid: {color: style.getPropertyValue("--bg-light").trim()},
                ticks: {color: muted, maxTicksLimit: 5, precision: 0} }
        }
        if (charts.has(key)) {
            const chart = charts.get(key)
            chart.data.datasets[0] = dataset
            chart.options.scales = scales
            chart.update("none")
            return
        }
        charts.set(key, new Chart(canvas, {
            type: "line", data: {datasets: [dataset]},
            options: {
                animation: false, maintainAspectRatio: false, scales,
                interaction: {mode: "nearest", axis: "x", intersect: false},
                plugins: {legend: {display: false}, tooltip: {callbacks: {
                    title: items => time(items[0].parsed.x, true),
                    label: item => item.parsed.y + " ms"
                }}}
            }
        }))
    }

    function showEvents(events) {
        const target = get("events")
        const list = events.filter(row =>
            !["AUDIO_PLAYBACK_STATS", "AUDIO_UDP_WINDOW"].includes(row.event) &&
            (row.outcome !== "requested" || row.action === "disconnect")
        ).slice(-50).reverse()
        const text = JSON.stringify(list)
        if (text === lastEvents) return
        lastEvents = text
        target.replaceChildren()
        if (!list.length) target.textContent = msg.noEvents
        for (const row of list) {
            const item = document.createElement("details")
            const summary = document.createElement("summary")
            const stamp = document.createElement("time")
            stamp.dateTime = row.time
            stamp.textContent = time(row.time, true)
            const label = document.createElement("span")
            const action = row.action === "pause" && !row.paused ? "resume" : row.action
            const title = row.early_end ? msg.early : msg[action] || msg[row.reason] || msg[row.event] || row.event
            const ms = row.gap_ms ?? row.pause_ms ?? row.discord_ping_ms
            label.textContent = [title, row.source, msg[row.origin], row.outcome === "failed" && msg.failed,
                Number.isFinite(ms) && ms + " ms"].filter(Boolean).join(" · ")
            const code = document.createElement("pre")
            code.textContent = JSON.stringify(row, null, 2)
            summary.append(stamp, label)
            item.append(summary, code)
            target.append(item)
        }
    }

    function render() {
        if (!snapshot) return
        const max = Date.parse(snapshot.generated_at)
        const min = max - Number(range.value) * 60000
        const rows = snapshot.events.filter(row => Date.parse(row.time) >= min && Date.parse(row.time) <= max)
        status.textContent = rows.length ? msg.updated + " " + time(max, true) : msg.empty
        get("results").hidden = !rows.length
        const series = audioSeries(rows)
        draw("ping", series.ping, min, max)
        draw("udp", series.udp, min, max)
        showEvents(rows)
    }

    function stopRequests() {
        clearTimeout(timer)
        aborters.forEach(controller => controller.abort())
        aborters.clear()
    }

    async function request(file = false) {
        const button = file ? download : refresh
        if (button.disabled || !visible() || denied) return
        button.disabled = true
        const controller = new AbortController()
        aborters.add(controller)
        const timeout = setTimeout(() => controller.abort(), 15000)
        if (!snapshot && !file) status.textContent = msg.loading
        if (!file) clearTimeout(timer)
        error.hidden = true
        try {
            const response = await fetch("/api/audio-report" + (file ? "/download" : ""), {
                cache: "no-store", credentials: "same-origin", signal: controller.signal, redirect: "error"
            })
            if (!response.ok) {
                const details = await response.json().catch(() => ({}))
                throw {status: response.status, code: details.code, reference: details.reference}
            }
            if (file) {
                if (!response.headers.get("content-type")?.startsWith("application/x-ndjson")) throw Error()
                const blob = await response.blob()
                if (!aborters.has(controller)) return
                if (!blob.size) {
                    error.textContent = msg.noFile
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
                if (!aborters.has(controller)) return
                if (!Array.isArray(data.events) || !Number.isFinite(Date.parse(data.generated_at))) throw Error()
                snapshot = data
                render()
            }
        } catch (issue) {
            if (!aborters.has(controller)) return
            denied = issue.status === 401 || issue.status === 403
            if (denied) {
                stopRequests()
                clear()
                download.disabled = refresh.disabled = true
            }
            if (!snapshot) status.textContent = ""
            const message = issue.status === 401 ? msg.signIn : issue.status === 403 ? msg.denied :
                issue.code === "AUDIO_REPORT_ACCESS_UNAVAILABLE" ? msg.access : file ? msg.downloadFail : msg.retry
            const code = issue.code || (file ? "AUDIO_REPORT_DOWNLOAD_FAILED" : "AUDIO_REPORT_FETCH_FAILED")
            error.textContent = [message, code, issue.reference].filter(Boolean).join(" · ")
            error.hidden = false
        } finally {
            clearTimeout(timeout)
            aborters.delete(controller)
            button.disabled = denied
            if (!file && active && !denied) timer = setTimeout(() => request(), 30000)
        }
    }

    function sync() {
        if (visible() === active) return
        active = visible()
        if (active) {
            denied = false
            download.disabled = refresh.disabled = false
            request()
        } else {
            stopRequests()
            clear()
        }
    }
    panel.addEventListener("toggle", sync)
    document.addEventListener("visibilitychange", sync)
    new MutationObserver(sync).observe(page, {attributes: true, attributeFilter: ["style"]})
    new MutationObserver(render).observe(document.documentElement, {attributes: true, attributeFilter: ["class"]})
    range.addEventListener("change", render)
    refresh.addEventListener("click", () => request())
    download.addEventListener("click", () => request(true))
}

bindAudioDiagnostics(document.getElementById("audio-diagnostics"))
