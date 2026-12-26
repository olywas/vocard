const RADIO_FILE_SIZE = 64 * 1024;
const RADIO_MAX_STATIONS = 100;
const RADIO_COUNTRIES = new Set((
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ " +
    "CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR " +
    "GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP " +
    "KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS " +
    "MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU " +
    "RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG " +
    "UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW"
).split(" "));

function radioCountryNames(language) {
    try {
        return new Intl.DisplayNames([language], { type: "region" });
    } catch {
        return null;
    }
}

function radioCountryLabel(country, countryNames) {
    return RADIO_COUNTRIES.has(country) ? countryNames?.of(country) || country : "";
}

function matchRadioStations(stations, filter, search, countryNames) {
    const normalize = value => String(value ?? "").toLowerCase().normalize("NFD")
        .replace(/\p{M}/gu, "").replace(/ł/g, "l");
    const terms = normalize(search).trim().split(/\s+/).filter(Boolean);
    return stations.filter(station => {
        if (filter === "custom" && station.custom !== true) return false;
        if (filter === "international" && (!RADIO_COUNTRIES.has(station.country) || ["PL", "US"].includes(station.country))) return false;
        if ((filter === "PL" || filter === "US") && station.country !== filter) return false;
        const text = normalize([station.name, station.genre, station.country, radioCountryLabel(station.country, countryNames)].join(" "));
        return terms.every(term => text.includes(term));
    });
}

function radioCover(name) {
    const words = String(name).match(/[\p{L}\p{N}]+/gu) || [];
    const callsign = words[0]?.match(/^[A-Z]{3,4}$/)?.[0];
    const letters = callsign || (words.length > 1 ? words.slice(0, 2).map(word => [...word][0]).join("") : [...(words[0] || "FM")].slice(0, 2).join(""));
    const seed = [...name].reduce((sum, character) => sum + character.codePointAt(0), 0);
    return { letters: letters.toUpperCase(), palette: seed % 6 };
}

function initRadioControls(library) {
    const filters = document.getElementById("radio-filters");
    if (!filters) return;
    const search = document.getElementById("radio-search");
    const list = document.getElementById("radio-stations");
    library.radioCountryNames = radioCountryNames(document.documentElement.lang);
    filters.addEventListener("click", event => {
        const button = event.target.closest("button[data-radio-filter]");
        if (!button || button.getAttribute("aria-pressed") === "true") return;
        filters.querySelector("[aria-pressed=true]").setAttribute("aria-pressed", "false");
        button.setAttribute("aria-pressed", "true");
        library.radioFilter = button.dataset.radioFilter;
        library.renderRadioStations();
    });
    search.addEventListener("input", () => {
        library.radioSearch = search.value;
        library.renderRadioStations();
    });
    list.addEventListener("error", event => {
        if (event.target.matches("img")) event.target.hidden = true;
    }, true);
    const panel = document.getElementById("radio-import");
    if (panel) library.player.radioImport = new RadioImport(panel, library.player);
}

// The server independently validates and resolves stream addresses before playing them.
function radioImportUrl(value) {
    const url = typeof value === "string" ? value.trim() : "";
    const parts = /^https:\/\/([a-z0-9.-]+)(?::443)?(\/[a-z0-9._~/-]*)?$/i.exec(url);
    if (!parts || url.length > 512) throw new Error("URL");
    const [, host, path = "/"] = parts;
    const labels = host.toLowerCase().split(".");
    const suffix = labels.at(-1);
    const reserved = /^(localhost|local|internal|lan|home|arpa|onion|invalid|test|example)$/;
    if (host.length > 253 || labels.length < 2 || !/^[a-z]{2,63}$/.test(suffix) || reserved.test(suffix) ||
        labels.some(label => !/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))) {
        throw new Error("URL");
    }
    const segments = path.split("/").filter(Boolean);
    const last = segments.at(-1)?.toLowerCase() || "";
    const privateSegment = /^(api[-_]?key|access[-_]?token|auth|credentials?|key|password|secret|signature|signed|token)([-_.]|$)/i;
    const unsupportedMount = /(^|[-_])(aacp?|asx|dash|flac|hls|m3u8?|m4a|mpd|ogg|opus|playlist|pls|wav|wma)$/;
    if (path.includes("//") || segments.some(segment => segment === "." || segment === ".." || privateSegment.test(segment)) ||
        (last.includes(".") && !last.endsWith(".mp3")) || unsupportedMount.test(last)) {
        throw new Error("URL");
    }
    return new URL(url).href;
}

function radioImportText(value, limit, error, optional = false) {
    if (value === undefined && optional) return "";
    if (typeof value !== "string" || /[<>\p{C}]|[^\S ]/u.test(value)) throw new Error(error);
    const text = value.trim();
    if ((!text && !optional) || [...text].length > limit) throw new Error(error);
    return text;
}

function radioImportStation(value) {
    if (!value || typeof value !== "object" || Array.isArray(value) ||
        Object.keys(value).some(key => !["name", "url", "genre", "country"].includes(key))) throw new Error("JSON");
    const name = radioImportText(value.name, 80, "NAME");
    const url = radioImportUrl(value.url);
    const country = radioImportText(value.country, 2, "COUNTRY", true);
    if (country && (!/^[a-z]{2}$/i.test(country) || !RADIO_COUNTRIES.has(country.toUpperCase()))) throw new Error("COUNTRY");
    const genre = radioImportText(value.genre, 60, "GENRE", true);
    return { name, url, country: country.toUpperCase(), genre };
}

function radioImportBytes(text) {
    if (text.length > RADIO_FILE_SIZE || new TextEncoder().encode(text).length > RADIO_FILE_SIZE) throw new Error("SIZE");
    return text;
}

function parseRadioM3u(text) {
    const stations = [];
    let metadata = null;
    for (const rawLine of text.split(/\r\n|\n|\r/)) {
        const line = rawLine.trim();
        if (!line) continue;
        if (/^#EXT-X-/i.test(line)) throw new Error("M3U");
        if (/^#EXTINF:/i.test(line)) {
            const info = /^#EXTINF:((?:[^",]|"[^"]*")*),(.*)$/i.exec(line);
            if (metadata || !info) throw new Error("M3U");
            const attributes = new Map(Array.from(info[1].matchAll(/\b(tvg-name|tvg-country|group-title)="([^"]*)"/gi),
                match => [match[1].toLowerCase(), match[2]]));
            metadata = {
                name: info[2].trim() || attributes.get("tvg-name"),
                country: attributes.get("tvg-country"),
                genre: attributes.get("group-title"),
            };
        } else if (!line.startsWith("#")) {
            if (!metadata) throw new Error("M3U");
            stations.push({ ...metadata, url: line });
            metadata = null;
        }
    }
    if (metadata || !stations.length) throw new Error("M3U");
    return stations;
}

function parseRadioImport(text, type) {
    const input = radioImportBytes(text).replace(/^\uFEFF/, "");
    if (type !== "json") return parseRadioM3u(input);
    let list;
    try {
        list = JSON.parse(input);
    } catch {
        throw new Error("JSON");
    }
    if (!Array.isArray(list)) throw new Error("JSON");
    return list;
}

function radioImportJson(stations) {
    return radioImportBytes(JSON.stringify(stations, null, 2) + "\n");
}

function mergeRadioImport(stations, additions) {
    if (additions.length > RADIO_MAX_STATIONS) throw new Error("COUNT");
    const next = new Map(stations.map(station => [station.url, station]));
    let duplicates = 0;
    additions.forEach((value, index) => {
        let station;
        try {
            station = radioImportStation(value);
        } catch (error) {
            error.row = index + 1;
            throw error;
        }
        if (next.has(station.url)) duplicates++;
        else next.set(station.url, station);
    });
    if (next.size > RADIO_MAX_STATIONS) throw new Error("COUNT");
    const result = [...next.values()];
    radioImportJson(result);
    return { stations: result, added: additions.length - duplicates, duplicates };
}

class RadioImport {
    constructor(panel, player) {
        this.stations = [];
        this.saved = radioImportJson(this.stations);
        this.sequence = 0;
        this.panel = panel;
        this.player = player;
        this.form = panel.querySelector("form");
        this.file = panel.querySelector("#radio-import-file");
        this.paste = panel.querySelector("#radio-import-paste");
        this.pasteButton = panel.querySelector("#radio-import-add-paste");
        this.list = panel.querySelector("#radio-import-draft");
        this.download = panel.querySelector("#radio-import-download");
        this.status = panel.querySelector("#radio-import-status");
        this.note = panel.querySelector("#radio-import-note");
        this.reloadButton = panel.querySelector("#radio-import-reload");
        this.saveButton = panel.querySelector("#radio-import-save");
        panel.querySelector("#radio-import-close").addEventListener("click", () => panel.close());
        this.form.addEventListener("submit", event => {
            event.preventDefault();
            const { name, url, country, genre } = this.form.elements;
            if (this.add([{ name: name.value, url: url.value, country: country.value, genre: genre.value }])) this.form.reset();
        });
        this.pasteButton.addEventListener("click", () => {
            if (this.addText(this.paste.value, "m3u")) this.paste.value = "";
        });
        this.file.addEventListener("change", () => this.readFile());
        this.download.addEventListener("click", () => this.exportFile());
        this.reloadButton.addEventListener("click", () => this.requestConfig("getRadioConfig"));
        this.saveButton.addEventListener("click", () => this.requestConfig("setRadioConfig"));
        this.updateControls();
    }

    open() {
        this.panel.showModal();
        this.connectionChanged();
    }

    connectionChanged() {
        const botId = this.player.selectedBot?.id;
        if (botId !== this.botId) {
            this.revision = null;
            this.botId = botId;
            if (this.pending) {
                this.stopRequest();
                this.showConfigError({ code: "RADIO_CONFIG_CONNECTION" });
            }
        }
        this.updateControls();
        if (this.panel.open && this.player.selectedBot && !this.revision && !this.dirty && !this.pending) {
            this.requestConfig("getRadioConfig");
        }
    }

    requestConfig(op) {
        const bot = this.player.selectedBot;
        if (!bot || this.pending || this.reading) return;
        const requestId = ++this.sequence;
        const writing = op === "setRadioConfig";
        if (writing && (!this.editable || !this.revision || !this.dirty)) return;
        this.pending = {
            requestId, op, botId: bot.id,
            timer: setTimeout(() => {
                this.stopRequest();
                this.revision = null;
                this.showConfigError({ code: "RADIO_CONFIG_TIMEOUT" });
                this.updateControls();
            }, 15_000),
        };
        this.updateControls();
        const labels = localeTexts.radio.import;
        this.status.textContent = writing ? labels.saving : labels.loading;
        this.player.send({
            op, requestId,
            ...(writing ? { revision: this.revision, stations: this.stations } : {}),
        });
    }

    stopRequest() {
        clearTimeout(this.pending.timer);
        this.pending = null;
    }

    showConfigError({ code, reference }) {
        const errors = localeTexts.radio.import.configErrors;
        const safeCode = Object.hasOwn(errors, code) || code === IPC_RATE_LIMIT_CODE ? code : "RADIO_CONFIG_WRITE";
        const message = code === IPC_RATE_LIMIT_CODE ? localeTexts.ipcRateLimited : errors[safeCode];
        this.status.textContent = message + " (" + errorReference(safeCode, reference) + ")";
    }

    receive(data) {
        if (!this.pending || data.requestId !== this.pending.requestId) return;
        const { op, botId } = this.pending;
        this.stopRequest();
        const invalidRevision = (typeof data.revision !== "string" || !data.revision) &&
            (op === "setRadioConfig" || data.editable !== false || data.revision !== null);
        if (data.error || !Array.isArray(data.stations) || invalidRevision) {
            if (["RADIO_CONFIG_CONFLICT", "RADIO_CONFIG_OVERRIDE", "RADIO_CONFIG_FORBIDDEN"].includes(data.error?.code)) {
                this.revision = null;
            }
            this.showConfigError(data.error || { code: "RADIO_CONFIG_WRITE" });
            this.updateControls();
            return;
        }
        try {
            this.stations = mergeRadioImport([], data.stations).stations;
            this.saved = radioImportJson(this.stations);
        } catch {
            this.revision = null;
            this.showConfigError({ code: "RADIO_CONFIG_VALIDATION" });
            this.updateControls();
            return;
        }
        this.revision = data.revision;
        this.editable = data.editable === true;
        this.override = data.override === true;
        this.render();
        const labels = localeTexts.radio.import;
        this.status.textContent = op === "setRadioConfig" ? labels.applied : labels.loaded;
        if (this.player.selectedBot?.id === botId && Array.isArray(data.radioStations)) {
            this.player.selectedBot.radioStations = playableRadioStations(data.radioStations);
            this.player.library.renderRadioStations();
            this.player.updateTrackDetails();
        }
    }

    get dirty() {
        return radioImportJson(this.stations) !== this.saved;
    }

    updateControls() {
        const labels = localeTexts.radio.import;
        const connected = !!this.player.selectedBot;
        const waiting = !!this.pending;
        const busy = waiting || this.reading;
        this.note.textContent = "";
        if (!connected) this.note.textContent = localeTexts.radio.connecting;
        else if (this.override) this.note.textContent = labels.override;
        else if (this.editable === false && this.revision === null) this.note.textContent = labels.readOnly;
        for (const control of this.form.elements) control.disabled = waiting;
        for (const button of this.list.querySelectorAll("button")) button.disabled = waiting;
        this.file.disabled = !!busy;
        this.paste.disabled = waiting;
        this.pasteButton.disabled = waiting;
        this.download.disabled = !!busy || (!this.stations.length && !this.dirty);
        this.reloadButton.disabled = !!busy || !connected;
        this.reloadButton.textContent = this.dirty ? labels.discard : labels.reload;
        this.saveButton.disabled = !!busy || !connected || !this.editable || !this.revision || !this.dirty;
    }

    add(additions) {
        try {
            const result = mergeRadioImport(this.stations, additions);
            this.stations = result.stations;
            this.render();
            this.status.textContent = formatString(localeTexts.radio.import.added, result.added, result.duplicates);
            return true;
        } catch (error) {
            this.showError(error);
            return false;
        }
    }

    addText(text, type) {
        try {
            return this.add(parseRadioImport(text, type));
        } catch (error) {
            this.showError(error);
            return false;
        }
    }

    showError(error) {
        const messages = localeTexts.radio.import;
        const code = Object.hasOwn(messages.errors, error.message) ? error.message : "FILE";
        const text = messages.errors[code];
        const description = error.row ? formatString(messages.rowError, error.row, text) : text;
        this.status.textContent = description + " (RADIO_IMPORT_" + code + ")";
    }

    async readFile() {
        const file = this.file.files[0];
        if (!file) return;
        this.reading = true;
        this.updateControls();
        try {
            if (file.size > RADIO_FILE_SIZE) throw new Error("SIZE");
            const extension = /\.(json|m3u8?)$/i.exec(file.name);
            if (!extension) throw new Error("FILE_TYPE");
            const bytes = await file.arrayBuffer();
            const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
            this.addText(text, extension[1].toLowerCase() === "json" ? "json" : "m3u");
        } catch (error) {
            this.showError(error);
        } finally {
            this.file.value = "";
            this.reading = false;
            this.updateControls();
        }
    }

    render() {
        this.list.replaceChildren(...this.stations.map((station, index) => {
            const item = document.createElement("li");
            const name = document.createElement("p");
            name.textContent = [station.name, station.country, station.genre].filter(Boolean).join(" · ");
            const remove = document.createElement("button");
            remove.type = "button";
            remove.textContent = localeTexts.radio.import.remove;
            remove.setAttribute("aria-label", formatString(localeTexts.radio.import.removeStation, station.name));
            remove.addEventListener("click", () => {
                this.stations.splice(index, 1);
                this.render();
                this.status.textContent = formatString(localeTexts.radio.import.removed, station.name);
                const nextItem = this.list.children[Math.min(index, this.list.children.length - 1)];
                (nextItem?.querySelector("button") || this.form.elements.name).focus();
            });
            item.append(name, remove);
            return item;
        }));
        this.list.hidden = !this.stations.length;
        this.updateControls();
    }

    exportFile() {
        try {
            const blob = new Blob([radioImportJson(this.stations)], { type: "application/json" });
            const href = URL.createObjectURL(blob);
            const link = document.createElement("a");
            link.href = href;
            link.download = "radio.json";
            link.click();
            setTimeout(() => URL.revokeObjectURL(href), 1000);
            this.status.textContent = localeTexts.radio.import.saved;
        } catch {
            this.showError(new Error("DOWNLOAD"));
        }
    }
}
