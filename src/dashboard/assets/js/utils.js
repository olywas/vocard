const HTML_ENTITIES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const IPC_RATE_LIMIT_CODE = "IPC_REQUEST_RATE_LIMITED";

function errorReference(code, reference) {
    return typeof reference === "string" && /^[a-f0-9]{32}$/.test(reference)
        ? `${code} · ${reference}` : code;
}

function ipcRateLimitMessage(reference) {
    return `${localeTexts.ipcRateLimited} (${errorReference(IPC_RATE_LIMIT_CODE, reference)})`;
}

// Preferences must not prevent startup in privacy mode.
const preferences = {
    getItem(key) {
        try { return localStorage.getItem(key); } catch { return null; }
    },
    setItem(key, value) {
        try { localStorage.setItem(key, value); } catch { /* Optional preference. */ }
    },
};

function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, character => HTML_ENTITIES[character]);
}

function webUrl(value) {
    if (typeof value !== "string") return "";
    try {
        const url = new URL(value);
        if ((url.protocol === "https:" || url.protocol === "http:") && !url.username && !url.password) {
            return url.href;
        }
    } catch {
        return "";
    }
    return "";
}

function imageUrl(value, fallback = "") {
    if (typeof value === "string" && /^\/static\/img\/[\w-]+\.(?:png|svg|ico)$/i.test(value)) {
        return value;
    }
    return webUrl(value) || fallback;
}

function msToReadableTime(ms) {
    let totalSeconds = Math.floor(ms / 1000);

    let hours = Math.floor(totalSeconds / 3600);
    let minutes = Math.floor((totalSeconds % 3600) / 60);
    let seconds = totalSeconds % 60;

    minutes = (minutes < 10) ? "0" + minutes : minutes;
    seconds = (seconds < 10) ? "0" + seconds : seconds;

    let timeString = "";
    if (hours > 0) {
        timeString += hours + ":" + minutes + ":" + seconds;
    } else {
        timeString += minutes + ":" + seconds;
    }

    return timeString;
}

function shuffleArray(array) {
    for (let i = array.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [array[i], array[j]] = [array[j], array[i]];
    }
}

function darkenColor(rgb, percent) {
    return rgb.map(color => Math.max(0, Math.min(255, Math.floor(color * (1 - percent)))));
}

function isDarkColor(rgb) {
    const brightness = (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]);
    return brightness < 128;
}

function capitalize(string) {
    if (!string) return '';
    return string.charAt(0).toUpperCase() + string.slice(1);
}

function formatString(str, ...args) {
    return str.replace(/{(\d+)}/g, (match, number) => typeof args[number] !== 'undefined' ? args[number] : match);
};
