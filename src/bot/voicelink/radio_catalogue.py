"""Read the administrator's optional radio catalogue without contacting any station."""
import json
import logging
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4


IMPORT_FILE = Path("/config/radio.json")
MAX_BYTES = 64 * 1024
MAX_ROWS = 100
MISSING_REVISION = "missing"
PUBLIC_SUFFIX_EXCLUSIONS = {"arpa", "example", "home", "internal", "invalid", "lan", "local", "localhost", "onion", "test"}
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
STREAM_PATH = re.compile(r"/[A-Za-z0-9._~/-]*")
NON_MP3 = re.compile(r"(?:^|[-_])(?:aacp?|asx|dash|flac|hls|m3u8?|m4a|mpd|ogg|opus|playlist|pls|wav|wma)$", re.I)
PRIVATE_SEGMENT = re.compile(
    r"^(?:api[-_]?key|access[-_]?token|auth|credentials?|key|password|secret|signature|signed|token)(?:[-_.]|$)", re.I
)
COUNTRIES = frozenset("""
    AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ
    CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR
    GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM
    JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP
    MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY
    QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN
    TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split())
LOG = logging.getLogger("vocard.radio")


def radio_url_key(url):
    """Compare host/scheme and default ports without rewriting the playable URL."""
    try:
        parts = urlsplit(url)
        host = parts.netloc.lower()
        if (parts.scheme, parts.port) in {("http", 80), ("https", 443)}:
            host = host.rsplit(":", 1)[0]
        return parts._replace(netloc=host, path=parts.path or "/").geturl()
    except ValueError:
        return url


def public_stream_host(value):
    """Recognize public URL syntax. The administrator supplies a trusted MP3 source."""
    if (not isinstance(value, str) or not value.isascii() or not 1 <= len(value) <= 512
            or re.search(r"[^!-~]|[?#]", value)):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme != "https" or parts.port not in (None, 443) or parts.username is not None:
            return None
    except ValueError:
        return None

    host = parts.hostname or ""
    if parts.netloc.lower() not in {host, f"{host}:443"}:
        return None
    labels = host.split(".")
    suffix = labels[-1]
    if (len(host) > 253 or len(labels) < 2 or not re.fullmatch(r"[a-z]{2,63}", suffix)
            or suffix in PUBLIC_SUFFIX_EXCLUSIONS or not all(DNS_LABEL.fullmatch(label) for label in labels)):
        return None

    path = parts.path or "/"
    pieces = path.strip("/").split("/")
    mount = pieces[-1].lower()
    if (not STREAM_PATH.fullmatch(path) or "//" in path
            or any(piece in {".", ".."} or PRIVATE_SEGMENT.match(piece) for piece in pieces)
            or NON_MP3.search(mount) or ("." in mount and not mount.endswith(".mp3"))):
        return None
    return host


def _text(value, minimum, maximum):
    if not isinstance(value, str) or any(not char.isprintable() or char in "<>" for char in value):
        return None
    value = value.strip()
    return value if minimum <= len(value) <= maximum else None


def _station(entry):
    if not isinstance(entry, dict) or entry.keys() - {"name", "url", "country", "genre"}:
        return None
    name = _text(entry.get("name"), 1, 80)
    genre = _text(entry.get("genre", ""), 0, 60)
    country = _text(entry.get("country", ""), 0, 2)
    url = entry.get("url")
    if (name is None or genre is None or country is None
            or (country and (not country.isascii() or country.upper() not in COUNTRIES))
            or not public_stream_host(url)):
        return None
    return {"name": name, "genre": genre, "country": country.upper(), "url": url}


def _warn(reason, detail, *args):
    LOG.warning(
        "AUDIO_RADIO_IMPORT_%s id=%s timestamp=%s release=%s stage=startup " + detail,
        reason, uuid4().hex, datetime.now(timezone.utc).isoformat(timespec="seconds"),
        os.getenv("VOCARD_RELEASE", "dev"), *args,
    )


class RadioConfigError(Exception):
    def __init__(self, reason):
        self.code = f"RADIO_CONFIG_{reason}"
        super().__init__(self.code)


def _read_file(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise RadioConfigError("READ")
            raw = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RadioConfigError("READ") from error

    if len(raw) > MAX_BYTES:
        raise RadioConfigError("SIZE")
    return raw


def _revision(raw):
    return MISSING_REVISION if raw is None else sha256(raw).hexdigest()


def _stations(entries):
    if not isinstance(entries, list) or len(entries) > MAX_ROWS:
        raise RadioConfigError("LIST")
    stations = {}
    rejected = 0
    for entry in entries:
        station = _station(entry)
        if station is None:
            rejected += 1
            continue
        stations.setdefault(radio_url_key(station["url"]), station)
    return stations, rejected


def read_import(path):
    try:
        raw = _read_file(path)
    except RadioConfigError as error:
        _warn(error.code.removeprefix("RADIO_CONFIG_"), "Check the type, size and accessibility of /config/radio.json.")
        return {}, None
    if raw is None:
        return {}, MISSING_REVISION
    try:
        entries = json.loads(raw.decode("utf-8-sig"))
        stations, rejected = _stations(entries)
    except (ValueError, RecursionError):
        _warn("JSON", "Use UTF-8 JSON for /config/radio.json.")
        return {}, None
    except RadioConfigError:
        _warn("LIST", "Use a JSON list of up to %s stations in /config/radio.json.", MAX_ROWS)
        return {}, None
    if rejected:
        _warn("ROWS", "Review %s invalid station rows in /config/radio.json.", rejected)
    return stations, _revision(raw)


def write_import(path, entries, revision):
    try:
        stations, rejected = _stations(entries)
    except RadioConfigError as error:
        raise RadioConfigError("VALIDATION") from error
    if rejected or len(stations) != len(entries):
        raise RadioConfigError("VALIDATION")

    raw = (json.dumps(list(stations.values()), ensure_ascii=False, indent=2) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise RadioConfigError("VALIDATION")
    if _revision(_read_file(path)) != revision:
        raise RadioConfigError("CONFLICT")

    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix=".radio-", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        # Catch a second editor changing the file while the replacement was written.
        if _revision(_read_file(path)) != revision:
            raise RadioConfigError("CONFLICT")
        os.replace(temporary, path)
        temporary = None
    except OSError as error:
        raise RadioConfigError("WRITE") from error
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                _warn("CLEANUP", "Check leftover .radio-* files in /config.")

    if hasattr(os, "O_DIRECTORY"):
        try:
            descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            _warn("DURABILITY", "/config/radio.json was replaced. The filesystem could not sync its parent directory.")
    return stations, _revision(raw)


def custom_station_id(key):
    return f"custom-{sha256(key.encode()).hexdigest()[:24]}"


def custom_station(url, named):
    host = public_stream_host(url)
    if host is None:
        return None
    key = radio_url_key(url)
    row = named.get(key) or {"name": host, "genre": "", "country": ""}
    return {
        **row, "url": url, "id": custom_station_id(key), "logo": "", "custom": True,
    }
