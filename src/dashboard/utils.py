import aiohttp
import gettext
import logging
import re
import sass
import os

from logging.handlers import TimedRotatingFileHandler
from functools import lru_cache

from quart import request
from jsmin import jsmin

from typing import (
    Dict,
    Any
)

DISCORD_API_BASE_URL = 'https://discord.com/api/v10'
VERSION_REQUIRED = "2.7.2"

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(ROOT_DIR, "assets")

# SCSS paths
SCSS_DIR = os.path.join(ASSETS_DIR, "scss")
CSS_DIR = os.path.join(ROOT_DIR, "static", "css")

JS_SOURCE_DIR = os.path.join(ASSETS_DIR, "js")
JS_OUTPUT_DIR = os.path.join(ROOT_DIR, "static", "js")

# Supported Languages
DEFAULT_LANGUAGE = "pl"
LANGUAGE_COOKIE = "__Host-vocard_language"
LANGUAGES: Dict[str, Dict[str, str]] = {"pl": {"name": "Polski"}, "en": {"name": "English"}}

LOGGER = logging.getLogger("dashboard")

class ColoredFormatter(logging.Formatter):
    LEVEL_COLORS = [
        (logging.DEBUG, '\x1b[40;1m'),
        (logging.INFO, '\x1b[34;1m'),
        (logging.WARNING, '\x1b[33;1m'),
        (logging.ERROR, '\x1b[31m'),
        (logging.CRITICAL, '\x1b[41m'),
    ]

    FORMATS = {
        level: logging.Formatter(
            f'\x1b[30;1m%(asctime)s\x1b[0m {colour}%(levelname)-8s\x1b[0m \x1b[35m%(name)s\x1b[0m %(message)s',
            '%Y-%m-%d %H:%M:%S',
        )
        for level, colour in LEVEL_COLORS
    }

    def format(self, record):
        formatter = self.FORMATS.get(record.levelno, self.FORMATS[logging.DEBUG])

        if record.exc_info:
            text = formatter.formatException(record.exc_info)
            record.exc_text = f'\x1b[31m{text}\x1b[0m'

        output = formatter.format(record)
        record.exc_text = None
        return output

def setup_logging(log_settings: Dict[str, Any]):
    root_logger = logging.getLogger()

    if (LOG_FILE := log_settings.get("file", {})).get("enable", True):
        log_path = os.path.abspath(LOG_FILE.get("path", "./logs"))
        if not os.path.exists(log_path):
            os.makedirs(log_path)

        # Create a file handler
        file_handler = TimedRotatingFileHandler(
            filename=f'{log_path}/vocard.log',
            encoding="utf-8",
            backupCount=log_settings.get("max-history", 30),
            when="d"
        )
        file_handler.namer = lambda name: name.replace(".log", "") + ".log"
        file_handler.setFormatter(logging.Formatter('{asctime} [{levelname:<8}] {name}: {message}', '%Y-%m-%d %H:%M:%S', style='{'))
        root_logger.addHandler(file_handler)

        for log_name, log_level in log_settings.get("level", {}).items():
            _logger = logging.getLogger(log_name)
            _logger.setLevel(log_level)

    consoleHandler = logging.StreamHandler()
    consoleHandler.setFormatter(ColoredFormatter())
    root_logger.addHandler(consoleHandler)

def preferred_language(cookies) -> str:
    language = cookies.get(LANGUAGE_COOKIE)
    return language if language in LANGUAGES else DEFAULT_LANGUAGE


def get_locale() -> str:
    return preferred_language(request.cookies)


@lru_cache(maxsize=16)
def get_messages(language):
    return gettext.translation("messages", os.path.join(ROOT_DIR, "translations"), [language], fallback=True)


def localize_bot_message(payload, language):
    if payload.get("op") in {"initBot", "radioStations", "radioConfig"} and "radioStations" in payload:
        translate = get_messages(language).gettext
        return {**payload, "radioStations": [
            {**station, "genre": translate(station["genre"])} for station in payload["radioStations"]
        ]}
    message = payload.get("msg")
    if not isinstance(message, str):
        return payload
    messages = get_messages(language)
    msgid = payload.get("msgId")
    if isinstance(msgid, str) and isinstance(payload.get("msgArgs"), list):
        try:
            message = messages.gettext(msgid).format(*payload["msgArgs"])
        except (IndexError, KeyError, ValueError, AttributeError):
            pass
    else:
        message = messages.gettext(message)
    return {**payload, "msg": message}

def process_js_files() -> None:
    """
    Compress and obfuscate JavaScript files from the source directory
    and save them to the output directory.
    """
    os.makedirs(JS_OUTPUT_DIR, exist_ok=True)

    for js_file in os.listdir(JS_SOURCE_DIR):
        if js_file.endswith(".js"):
            input_path = os.path.join(JS_SOURCE_DIR, js_file)
            output_path = os.path.join(JS_OUTPUT_DIR, js_file.replace(".js", ".min.js"))

            try:
                # Compress the JS file
                with open(input_path, "r", encoding="utf-8") as source_file:
                    compressed_js = jsmin(source_file.read(), quote_chars="'\"`")

                # Write compiled JS to the JS directory
                with open(output_path, "w", encoding="utf-8") as js_file:
                    js_file.write(compressed_js)

                LOGGER.debug(f"Successfully processed {js_file}.")
            except Exception as e:
                LOGGER.error(f"Error processing {js_file}: {e}")

    LOGGER.info("Finished processing JavaScript files.")

def compile_scss() -> None:
    """
    Compile SCSS files from the SCSS directory into CSS,
    handling imports properly by compiling only entry-point SCSS files.
    """
    os.makedirs(CSS_DIR, exist_ok=True)

    for scss_file in os.listdir(SCSS_DIR):
        if scss_file.endswith(".scss") and not scss_file.startswith("_"):
            scss_path = os.path.join(SCSS_DIR, scss_file)
            css_path = os.path.join(CSS_DIR, scss_file.replace(".scss", ".css"))

            try:
                # Compile SCSS file
                compiled_css = sass.compile(filename=scss_path, include_paths=[SCSS_DIR], output_style="compressed")

                # Write compiled CSS to the CSS directory
                with open(css_path, "w", encoding="utf-8") as css_file:
                    css_file.write(compiled_css)

                LOGGER.debug(f"Successfully compiled {scss_file}.")
            except Exception as e:
                LOGGER.error(f"Error compiling {scss_file}: {e}")

    LOGGER.info("Finished compiling SCSS files.")

def check_version(current_version: str) -> bool:
    match = re.fullmatch(r"v?([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})(?:b[0-9]{1,6})?", current_version or "")
    if not match:
        return False
    return tuple(map(int, match.groups())) >= tuple(map(int, VERSION_REQUIRED.split(".")))


async def requests_api(url: str, method: str = "GET", data: dict = None, headers: dict = None):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
            async with client.request(method, url, data=data, headers=headers, allow_redirects=False) as response:
                if response.status != 200:
                    LOGGER.warning("dashboard DISCORD_API_STATUS method=%s path=%s status=%s",
                                   method, response.url.path, response.status)
                    return None
                return await response.json()
    except (aiohttp.ClientError, TimeoutError, ValueError) as error:
        LOGGER.warning("dashboard DISCORD_API_REQUEST_FAILED method=%s error=%s", method, type(error).__name__)
        return None
