"""MIT License

Copyright (c) 2023 - present Vocard Development

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import collections
from .exceptions import FilterInvalidArgument, FilterTagAlreadyInUse, FilterTagInvalid

from dataclasses import dataclass
from typing import (
    Dict,
    List
)

TIMESCALE_DEFAULTS = {"speed": 1, "pitch": 1, "rate": 1}
MAX_EFFECT_FADE_MS = 5_000
MAX_EFFECT_FADE_BRANCHES = 16  # Match the extension's PCM work limit.
_FLOAT_MAX = float.fromhex("0x1.fffffep127")
_FLOAT_MIN_NORMAL = float.fromhex("0x1p-126")
_FLOAT_RANGE = (-_FLOAT_MAX, _FLOAT_MAX)
# Match the ranges of the Lavalink VocardFxExtension. The native filters accept other values.
EFFECT_FADE_RANGES = {
    "timescale": dict.fromkeys(TIMESCALE_DEFAULTS, (0.05, 5)),
    "karaoke": dict.fromkeys(("level", "monoLevel", "filterBand", "filterWidth"), _FLOAT_RANGE),
    "tremolo": {"frequency": (_FLOAT_MIN_NORMAL, _FLOAT_MAX), "depth": (0, 1)},
    "vibrato": {"frequency": (_FLOAT_MIN_NORMAL, 14), "depth": (0, 1)},
    "distortion": dict.fromkeys(("sinOffset", "sinScale", "cosOffset", "cosScale",
                                 "tanOffset", "tanScale", "offset", "scale"), _FLOAT_RANGE),
    "rotation": {"rotationHz": _FLOAT_RANGE},
    "lowPass": {"smoothing": _FLOAT_RANGE},
}


def supports_effect_fade(effects):
    for name, options in effects.items():
        ranges = EFFECT_FADE_RANGES[name]
        if not isinstance(options, dict) or any(
            key not in ranges or type(value) not in (int, float) or not ranges[key][0] <= value <= ranges[key][1]
            for key, value in options.items()
        ):
            return False
    return True


def effect_filter_payload(filters, effect):
    payload = {name: value for name, value in filters.items() if name not in EFFECT_FADE_RANGES}
    payload["pluginFilters"] = {**payload.get("pluginFilters", {}), "vocardFx": effect}
    return payload


@dataclass(frozen=True)
class EffectFade:
    playback_id: str
    started: float
    duration_ms: int
    timescale_before: dict
    timescale_after: dict
    fixed_before: list[tuple[dict, float]]
    fixed_after: dict
    timescale_durations: dict | None = None

    def at(self, now):
        elapsed_ms = max(0, (now - self.started) * 1_000)
        def remaining(duration):
            return max(1, round(duration - elapsed_ms)) if duration > elapsed_ms else 0

        def blend(duration):
            t = min(1, elapsed_ms / duration) if duration else 1
            return t * t * (3 - 2 * t)

        durations = self.timescale_durations or dict.fromkeys(TIMESCALE_DEFAULTS, self.duration_ms)
        timescale = {name: start + (self.timescale_after[name] - start) * blend(durations[name])
                     for name, start in self.timescale_before.items()}
        remaining_durations = {name: remaining(duration) for name, duration in durations.items()}
        mix = blend(self.duration_ms)
        branches = [(effects, weight * (1 - mix) + (mix if effects == self.fixed_after else 0))
                    for effects, weight in self.fixed_before]
        if mix > 0 and not any(effects == self.fixed_after for effects, _ in branches):
            branches.append((self.fixed_after, mix))
        # Bound the CPU spent rendering repeated, overlapping changes.
        branches = [branch for branch in branches if branch[1] > 0]
        if len(branches) > MAX_EFFECT_FADE_BRANCHES:
            branches = sorted(branches, key=lambda branch: branch[1], reverse=True)[:MAX_EFFECT_FADE_BRANCHES]
            weight_sum = sum(weight for _, weight in branches)
            branches = [(effects, weight / weight_sum) for effects, weight in branches]
        return remaining(self.duration_ms), timescale, branches, remaining_durations


class Filter:
    """
    The base class for all filters.
    You can use these filters if you have the latest Lavalink version
    installed. If you do not have the latest Lavalink version,
    these filters will not work.
    """
    def __init__(self):
        self.payload: Dict[str, float] = None
        self.scope: Dict[str, List[int]] = None
        self.tag: str = None

    def _init_with_scope(self, scope: Dict[str, List[int]], **kwargs):
        self.scope = scope
        for prop, (min_val, max_val) in scope.items():
            setattr(self, prop, kwargs.get(prop, scope[prop][0]))
            if not min_val <= getattr(self, prop) <= max_val:
                raise FilterInvalidArgument(f"{self.__class__.__name__} {prop} must be between {min_val} and {max_val}.")
        self.tag = kwargs.get("tag")
        self.payload = {self.__class__.__name__.lower(): {prop: getattr(self, prop) for prop in scope}}

class Filters:
    def __init__(self) -> None:
        self._filters: List[Filter] = []
        self._panel_effect_tags: set[str] = set()
        self._equalizer = (0,) * 15
        self._speed = self._pitch = 1

    def copy(self):
        filters = Filters()
        filters._filters = self._filters.copy()
        filters._panel_effect_tags = self._panel_effect_tags.copy()
        filters._equalizer = self._equalizer
        filters._speed = self._speed
        filters._pitch = self._pitch
        return filters

    def set_mixer(self, values):
        mixer = self.mixer
        if "equalizer" in values:
            self._equalizer = tuple(values["equalizer"])
            self._filters = [filter for filter in self._filters if "equalizer" not in filter.payload]
        if "speed" in values or "pitch" in values:
            self._speed = values.get("speed", mixer["speed"])
            self._pitch = values.get("pitch", mixer["pitch"])
            self._filters = [filter for filter in self._filters if "timescale" not in filter.payload]
        self._panel_effect_tags.intersection_update(effect.tag for effect in self._filters)

    @property
    def mixer(self):
        payload = self.get_all_payloads()
        equalizer = payload.get("equalizer")
        timescale = payload.get("timescale", {})
        return {"equalizer": [band["gain"] for band in equalizer] if equalizer else [0] * 15,
                "speed": timescale.get("speed", 1), "pitch": timescale.get("pitch", 1)}

    def add_filter(self, *, filter: Filter, panel_effect=False) -> None:
        if self.has_filter(filter_tag=filter.tag):
            raise FilterTagAlreadyInUse("A filter with that tag is already in use")
        self._filters.append(filter)
        if panel_effect:
            self._panel_effect_tags.add(filter.tag)

    def remove_filter(self, *, filter_tag: str) -> None:
        if not self.has_filter(filter_tag=filter_tag):
            raise FilterTagInvalid("A filter with that tag was not found.")

        for index, filter in enumerate(self._filters):
            if filter.tag == filter_tag:
                del self._filters[index]
        self._panel_effect_tags.discard(filter_tag)

    def has_filter(self, *, filter_tag: str) -> bool:
        return any(f for f in self._filters if f.tag == filter_tag)

    def reset_filters(self, *, reset_mixer=True) -> None:
        self._filters = []
        self._panel_effect_tags.clear()
        if reset_mixer:
            self._equalizer = (0,) * 15
            self._speed = self._pitch = 1

    def get_all_payloads(self) -> dict:
        payload = {}
        if any(self._equalizer):
            payload.update(Equalizer(levels=enumerate(self._equalizer)).payload)
        if self._speed != 1 or self._pitch != 1:
            payload.update(Timescale(speed=self._speed, pitch=self._pitch).payload)
        for filter in self._filters:
            for name, value in filter.payload.items():
                payload["lowPass" if name == "lowpass" else name] = value
        return payload

    def steady_effect_payload(self, filters):
        if not self._panel_effect_tags:
            return None
        effects = {name: values for name, values in filters.items() if name in EFFECT_FADE_RANGES}
        if not effects or not supports_effect_fade(effects):
            return None
        # Equal endpoints keep the effect steady even on older versions of the extension.
        return effect_filter_payload(filters, {"durationMs": 1, "from": effects, "to": effects})

    def get_filters(self) -> List[Filter]:
        return self._filters

    @classmethod
    def get_available_filters(cls) -> Dict[str, Filter]:
        return {
            "karaoke": Karaoke,
            "tremolo": Tremolo,
            "vibrato": Vibrato,
            "rotation": Rotation,
            "distortion": Distortion,
            "lowpass": LowPass,
            "nightcore": Timescale.nightcore,
            "vaporwave": Timescale.vaporwave,
            "8d": Rotation.nightD,
        }

class Equalizer(Filter):
    """
    Filter which represents a 15 band equalizer.
    You can adjust the dynamic of the sound using this filter.
    i.e: Applying a bass boost filter to emphasize the bass in a song.
    The format for the levels is: List[Tuple[int, float]]
    """

    def __init__(self, *, tag: str = "equalizer", levels: list):
        super().__init__()

        self.eq = self._factory(levels)
        self.raw = levels

        self.payload = {"equalizer": self.eq}
        self.tag = tag

    def _factory(self, levels: list):
        _dict = collections.defaultdict(int)

        _dict.update(levels)
        _dict = [{"band": i, "gain": _dict[i]} for i in range(15)]

        return _dict

    def __repr__(self) -> str:
        return f"<Voicelink.EqualizerFilter tag={self.tag} eq={self.eq} raw={self.raw}>"

    @classmethod
    def flat(cls):
        """Equalizer preset which represents a flat EQ board,
            with all levels set to their default values.
        """

        levels = [
            (0, 0.0), (1, 0.0), (2, 0.0), (3, 0.0), (4, 0.0),
            (5, 0.0), (6, 0.0), (7, 0.0), (8, 0.0), (9, 0.0),
            (10, 0.0), (11, 0.0), (12, 0.0), (13, 0.0), (14, 0.0)
        ]
        return cls(tag="flat", levels=levels)

    @classmethod
    def boost(cls):
        """Equalizer preset which boosts the sound of a track,
           making it sound fun and energetic by increasing the bass
           and the highs.
        """

        levels = [
            (0, -0.075), (1, 0.125), (2, 0.125), (3, 0.1), (4, 0.1),
            (5, .05), (6, 0.075), (7, 0.0), (8, 0.0), (9, 0.0),
            (10, 0.0), (11, 0.0), (12, 0.125), (13, 0.15), (14, 0.05)
        ]
        return cls(tag="boost", levels=levels)

    @classmethod
    def metal(cls):
        """Equalizer preset which increases the mids of a track,
            preferably one of the metal genre, to make it sound
            more full and concert-like.
        """

        levels = [
            (0, 0.0), (1, 0.1), (2, 0.1), (3, 0.15), (4, 0.13),
            (5, 0.1), (6, 0.0), (7, 0.125), (8, 0.175), (9, 0.175),
            (10, 0.125), (11, 0.125), (12, 0.1), (13, 0.075), (14, 0.0)
        ]

        return cls(tag="metal", levels=levels)

    @classmethod
    def piano(cls):
        """Equalizer preset which increases the mids and highs
            of a track, preferably a piano based one, to make it
            stand out.
        """

        levels = [
            (0, -0.25), (1, -0.25), (2, -0.125), (3, 0.0),
            (4, 0.25), (5, 0.25), (6, 0.0), (7, -0.25), (8, -0.25),
            (9, 0.0), (10, 0.0), (11, 0.5), (12, 0.25), (13, -0.025)
        ]
        return cls(tag="piano", levels=levels)

class Timescale(Filter):
    """Filter which changes the speed and pitch of a track.
       You can make some very nice effects with this filter,
       i.e: a vaporwave-esque filter which slows the track down
       a certain amount to produce said effect.
    """

    def __init__(
        self,
        *,
        tag: str = "timescale",
        speed: float = 1.0,
        pitch: float = 1.0,
        rate: float = 1.0
    ):
        super().__init__()
        self._init_with_scope({
            "speed": [0, 5],
            "pitch": [0, 5],
            "rate": [0, 5]
        }, tag=tag, speed=speed, pitch=pitch, rate=rate)

    @classmethod
    def vaporwave(cls):
        """Timescale preset which slows down the currently playing track,
        giving it the effect of a half-speed record/casette playing.

        This preset will assign the tag 'vaporwave'.
        """

        return cls(tag="vaporwave", speed=0.8, pitch=0.8)

    @classmethod
    def nightcore(cls):
        """Timescale preset which speeds up the currently playing track,
        which matches up to nightcore, a genre of sped-up music

        This preset will assign the tag 'nightcore'.
        """

        return cls(tag="nightcore", speed=1.25, pitch=1.3)

    def __repr__(self):
        return f"<Voicelink.TimescaleFilter tag={self.tag} payload={self.payload}>"

class Karaoke(Filter):
    """Filter which filters the vocal track from any song and leaves the instrumental.
       Best for karaoke as the filter implies.
    """

    def __init__(
        self,
        *,
        tag: str = "karaoke",
        level: float = 1.0,
        mono_level: float = 1.0,
        filter_band: float = 220.0,
        filter_width: float = 100.0
    ):
        super().__init__()
        self._init_with_scope({
            "level": [0, 5],
            "monoLevel": [0, 5],
            "filterBand": [0, 500],
            "filterWidth": [0, 300]
        }, tag=tag, level=level, monoLevel=mono_level, filterBand=filter_band, filterWidth=filter_width)

    def __repr__(self):
        return (f"<Voicelink.KaraokeFilter tag={self.tag} payload={self.payload}")

class Tremolo(Filter):
    """Filter which produces a wavering tone in the music,
       causing it to sound like the music is changing in volume rapidly.
    """

    def __init__(
        self,
        *,
        tag: str = "tremolo",
        frequency: float = 2.0,
        depth: float = 0.5
    ):
        super().__init__()
        self._init_with_scope({
            "frequency": [0, 5],
            "depth": [0, 1]
        }, tag=tag, frequency=frequency, depth=depth)

    def __repr__(self):
        return f"<Voicelink.TremoloFilter tag={self.tag} payload={self.payload}"

class Vibrato(Filter):
    """Filter which produces a wavering tone in the music, similar to the Tremolo filter,
       but changes in pitch rather than volume.
    """

    def __init__(
        self,
        *,
        tag: str = "vibrato",
        frequency: float = 2.0,
        depth: float = 0.5
    ):
        super().__init__()
        self._init_with_scope({
            "frequency": [0, 14],
            "depth": [0, 1]
        }, tag=tag, frequency=frequency, depth=depth)

    def __repr__(self):
        return f"<Voicelink.VibratoFilter tag={self.tag} payload={self.payload}"

class Rotation(Filter):
    """Filter which produces a stereo-like panning effect, which sounds like
    the audio is being rotated around the listener's head
    """

    def __init__(self, *, tag: str = "rotation", rotation_hertz: float = 5):
        super().__init__()
        self._init_with_scope({
            "rotationHz": [0, 10]
        }, tag=tag, rotationHz=rotation_hertz)

    @classmethod
    def nightD(cls):
        return cls(tag="8d", rotation_hertz=0.2)

    def __repr__(self) -> str:
        return f"<Voicelink.RotationFilter tag={self.tag} payload={self.payload}"

class ChannelMix(Filter):
    """Filter which manually adjusts the panning of the audio, which can make
    for some cool effects when done correctly.
    """

    def __init__(
        self,
        *,
        tag: str = "channelMix",
        left_to_left: float = 1,
        right_to_right: float = 1,
        left_to_right: float = 0,
        right_to_left: float = 0
    ):
        super().__init__()
        self._init_with_scope({
            "leftToLeft": [0, 1],
            "leftToRight": [0, 1],
            "rightToLeft": [0, 1],
            "rightToRight": [0, 1]
        }, tag=tag, leftToLeft=left_to_left, leftToRight=left_to_right, rightToLeft=right_to_left, rightToRight=right_to_right)

    def __repr__(self) -> str:
        return (f"<Voicelink.ChannelMix tag={self.tag} payload={self.payload}")

class Distortion(Filter):
    """Filter which generates a distortion effect. Useful for certain filter implementations where
    distortion is needed.
    """

    def __init__(
        self,
        *,
        tag: str = "distortion",
        sin_offset: float =  0,
        sin_scale: float = 1,
        cos_offset: float = 0,
        cos_scale: float = 1,
        tan_offset: float = 0,
        tan_scale: float = 1,
        offset: float = 0,
        scale: float = 1
    ):
        super().__init__()
        self._init_with_scope({
            "sinOffset": [0, 1],
            "sinScale": [0, 1],
            "cosOffset": [0, 1],
            "cosScale": [0, 1],
            "tanOffset": [0, 1],
            "tanScale": [0, 1],
            "offset": [0, 1],
            "scale": [0, 1],
        },
        tag = tag,
        sinOffset = sin_offset,
        sinScale = sin_scale,
        cosOffset = cos_offset,
        cosScale = cos_scale,
        tanOffset = tan_offset,
        tanScale = tan_scale,
        offset = offset,
        scale = scale)

    def __repr__(self) -> str:
        return (f"<Voicelink.Distortion tag={self.tag} payload={self.payload}")

class LowPass(Filter):
    """Filter which supresses higher frequencies and allows lower frequencies to pass.
    You can also do this with the Equalizer filter, but this is an easier way to do it.
    """

    def __init__(self, *, tag: str = "lowpass", smoothing: float = 20):
        super().__init__()
        self._init_with_scope({
            "smoothing": [0, 100]
        }, tag = tag, smoothing = smoothing)

    def __repr__(self) -> str:
        return f"<Voicelink.LowPass tag={self.tag} payload={self.payload}>"
