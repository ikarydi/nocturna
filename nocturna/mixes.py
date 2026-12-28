"""Long-play mixes: several approved tracks joined into one listen.

A mix is a release of kind "mix" whose take is compiled from its tracks' delivery files.
This module holds the parts that do not touch the database:

- camelot() / keys_compatible() / bpm_step(): do two neighbouring tracks suit each other?
- fit(): blockers (must fix before compiling) and warnings (worth a look) for a running order
- auto_order(): a clash-free running order that eases in from the slowest track
- tracklist() / description(): timestamps and the release description
- compile_audio(): equal-power crossfades with ffmpeg into one 24-bit FLAC
"""

import itertools
import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

from . import audio, human

DEFAULT_CROSSFADE_S = 8.0
MAX_BPM_STEP = 0.06       # neighbours may differ by up to 6 % (after half/double-time folding)
MIN_TRACKS = 2
WARN_MIN_TRACKS = 10
WARN_MIN_LENGTH_S = 3600  # Nyx's long mixes are 1 to 3 hours
ENERGY_LRA_LU = 6.0       # a track this far from the mix's median loudness range is an outlier
EXACT_SEARCH_MAX = 7      # try every order up to this many tracks; greedy + 2-opt above
BEATLESS_LANES = ("ambient",)  # lanes without a beat: their bpm is a rough, drumless estimate

# Camelot wheel: pitch class -> number, for minor (A) and major (B) keys.
_MINOR = {8: 1, 3: 2, 10: 3, 5: 4, 0: 5, 7: 6, 2: 7, 9: 8, 4: 9, 11: 10, 6: 11, 1: 12}
_MAJOR = {11: 1, 6: 2, 1: 3, 8: 4, 3: 5, 10: 6, 5: 7, 0: 8, 7: 9, 2: 10, 9: 11, 4: 12}
_PITCH = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_KEY = re.compile(r"^\s*([A-Ga-g])\s*([#♯b♭]?)\s*(m|min|minor|maj|major)?\s*$")
_CAMELOT = re.compile(r"^\s*(1[0-2]|[1-9])\s*([ABab])\s*$")


def camelot(key: str | None) -> str | None:
    """'C# minor' -> '12A', 'F major' -> '7B', '8A' -> '8A'; None when it cannot be read."""
    if not key:
        return None
    if m := _CAMELOT.match(key):
        return f"{int(m.group(1))}{m.group(2).upper()}"
    m = _KEY.match(key)
    if not m:
        return None
    letter, accidental, quality = m.groups()
    pitch = _PITCH[letter.upper()] + {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(accidental, 0)
    minor = (quality or "").lower() in ("m", "min", "minor")
    table, suffix = (_MINOR, "A") if minor else (_MAJOR, "B")
    return f"{table[pitch % 12]}{suffix}"


def _split(code: str) -> tuple[int, str]:
    return int(code[:-1]), code[-1]


def keys_compatible(a: str | None, b: str | None) -> bool | None:
    """Same Camelot number (incl. relative major/minor) or one step round the wheel on the
    same letter. None when either key is unknown."""
    ca, cb = camelot(a), camelot(b)
    if ca is None or cb is None:
        return None
    (na, la), (nb, lb) = _split(ca), _split(cb)
    if na == nb:
        return True
    return la == lb and (na - nb) % 12 in (1, 11)


def bpm_step(a: int | float | None, b: int | float | None) -> float | None:
    """Relative tempo difference after folding half/double time (120 vs 62 -> ~3 %)."""
    if not a or not b:
        return None
    ratio = max(a, b) / min(a, b)
    while ratio > 1.5:
        ratio /= 2
    return abs(ratio - 1)


@dataclass
class Track:
    release_id: int
    title: str
    catalog_no: str = ""
    lane: str = ""
    bpm: int | None = None
    key: str | None = None
    duration_s: float | None = None
    lra: float | None = None       # loudness range of its delivery file
    approved: bool = True
    has_delivery: bool = True


@dataclass
class Fit:
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    length_s: float = 0.0

    def as_dict(self) -> dict:
        return {"blockers": self.blockers, "warnings": self.warnings,
                "length_s": round(self.length_s, 1), "ok": not self.blockers}


def beatless(t: Track) -> bool:
    """A track with no beat to match (dark ambient, drones): tempo is a feel, not a grid."""
    lane = t.lane.lower()
    return any(word in lane for word in BEATLESS_LANES)


def _pair_problems(a: Track, b: Track) -> list[str]:
    """Clashes that stop a compile: keys always; tempo only where both tracks have a beat."""
    out = []
    if keys_compatible(a.key, b.key) is False:
        out.append(f"key clash: {a.title!r} ({a.key}, {camelot(a.key)}) → {b.title!r} "
                   f"({b.key}, {camelot(b.key)})")
    if not (beatless(a) or beatless(b)):
        out.extend(_tempo_jumps(a, b))
    return out


def _tempo_jumps(a: Track, b: Track) -> list[str]:
    out = []
    step = bpm_step(a.bpm, b.bpm)
    if step is not None and step > MAX_BPM_STEP:
        out.append(f"tempo jump: {a.title!r} ({a.bpm} bpm) → {b.title!r} ({b.bpm} bpm), "
                   f"{step:.0%} apart")
    return out


Fades = float | list[float]


def fades(crossfade: Fades, n: int) -> list[float]:
    """One crossfade per boundary between n tracks, from a single value or a list."""
    if isinstance(crossfade, (int, float)):
        return [float(crossfade)] * max(0, n - 1)
    out = [float(x) for x in crossfade]
    if len(out) != max(0, n - 1):
        raise ValueError(f"{n} tracks need {max(0, n - 1)} crossfades, got {len(out)}")
    return out


def mix_length(tracks: list[Track], crossfade_s: Fades) -> float:
    durations = [t.duration_s or 0.0 for t in tracks]
    return max(0.0, sum(durations) - sum(fades(crossfade_s, len(durations))))


def fit(tracks: list[Track], crossfade_s: Fades = DEFAULT_CROSSFADE_S,
        allow_clashes: str = "") -> Fit:
    """Check a running order. Blockers stop the compile; warnings are for the reviewer.

    allow_clashes: a reviewer's reason to allow mixed lanes and key clashes in this one mix.
    Those then become warnings (quoting the reason); every other blocker still blocks."""
    xf = fades(crossfade_s, len(tracks))
    result = Fit(length_s=mix_length(tracks, xf))
    allowed = f" (allowed for this mix: {allow_clashes})" if allow_clashes else ""

    def clash(msg: str) -> None:
        (result.warnings if allow_clashes else result.blockers).append(msg + allowed)

    if len(tracks) < MIN_TRACKS:
        result.blockers.append(f"add at least {MIN_TRACKS} tracks")
    lanes = sorted({t.lane.strip() for t in tracks})
    if len(lanes) > 1:
        clash("one lane per mix: tracks come from " + ", ".join(repr(x or "no lane") for x in lanes))
    seen: set[int] = set()
    for i, t in enumerate(tracks):
        if t.release_id in seen:
            result.blockers.append(f"{t.title!r} is in the mix twice")
        seen.add(t.release_id)
        if not t.approved:
            result.blockers.append(f"{t.title!r} ({t.catalog_no}) is not approved")
        if not t.has_delivery:
            result.blockers.append(f"{t.title!r} ({t.catalog_no}) has no delivery file")
        around = (xf[i - 1] if i > 0 else 0.0) + (xf[i] if i < len(xf) else 0.0)
        if t.duration_s is not None and t.duration_s < around + 5:
            result.blockers.append(f"{t.title!r} is too short for its crossfades ({around:g} s)")
        if camelot(t.key) is None:
            result.warnings.append(f"{t.title!r}: key unknown, not checked")
        if not t.bpm:
            result.warnings.append(f"{t.title!r}: tempo unknown, not checked")
    for a, b in itertools.pairwise(tracks):
        for msg in _pair_problems(a, b):
            if msg.startswith("key clash"):
                clash(msg)
            else:
                result.blockers.append(msg)
        if beatless(a) or beatless(b):  # no beat to match: the reviewer listens, nothing blocks
            result.warnings.extend(f"{msg} (no beat, so not blocking)" for msg in _tempo_jumps(a, b))
    for t in tracks:  # no running order can save a track that fits nobody: say which one
        others = [o for o in tracks if o is not t]
        if others and camelot(t.key) and all(keys_compatible(t.key, o.key) is False for o in others):
            result.warnings.append(f"{t.title!r} ({t.key}, {camelot(t.key)}) fits no other track's "
                                   "key: remove it or add a track that bridges to it")
    if tracks and len(tracks) < WARN_MIN_TRACKS:
        result.warnings.append(f"{len(tracks)} tracks; long mixes usually have {WARN_MIN_TRACKS}+")
    if tracks and result.length_s < WARN_MIN_LENGTH_S:
        result.warnings.append(f"mix runs {clock(result.length_s)}; Nyx's long mixes are 1 h or more")
    lras = [t.lra for t in tracks if t.lra is not None]
    if len(lras) >= 3:
        mid = median(lras)
        for t in tracks:
            if t.lra is not None and abs(t.lra - mid) > ENERGY_LRA_LU:
                result.warnings.append(f"energy outlier: {t.title!r} has {t.lra:.1f} LU loudness "
                                       f"range against the mix's {mid:.1f} LU")
    return result


# ------------------------------------------------------------------ ordering


def _cost(a: Track, b: Track) -> float:
    clashes = len(_pair_problems(a, b))
    step = bpm_step(a.bpm, b.bpm) or 0.0
    same_key = camelot(a.key) is not None and camelot(a.key) == camelot(b.key)
    return clashes * 1000 + step * 100 + (0 if same_key else 1)


def _order_cost(order: list[Track]) -> float:
    return sum(_cost(a, b) for a, b in itertools.pairwise(order))


def _slowest(tracks: list[Track]) -> Track:
    return min(tracks, key=lambda t: (t.bpm or 10_000, t.lra if t.lra is not None else 99))


def auto_order_keeping_closer(tracks: list[Track], keep_closer: bool) -> list[Track]:
    """auto_order, but a chosen closer stays last when the mix has one."""
    if keep_closer and len(tracks) > 2:
        return auto_order(tracks[:-1]) + tracks[-1:]
    return auto_order(tracks)


def auto_order(tracks: list[Track]) -> list[Track]:
    """A running order with no key or tempo clash where one exists, easing in from the slowest
    track. Exhaustive for small mixes, greedy then 2-opt for larger ones."""
    if len(tracks) < 3:
        return sorted(tracks, key=lambda t: t.bpm or 10_000)
    first = _slowest(tracks)
    rest = [t for t in tracks if t is not first]
    if len(tracks) <= EXACT_SEARCH_MAX:
        best = min((
            [first, *p] for p in itertools.permutations(rest)), key=_order_cost)
        if _order_cost(best) >= 1000:  # no clash-free order from the slowest; try any start
            best = min((list(p) for p in itertools.permutations(tracks)), key=_order_cost)
        return best
    order = [first]
    pool = rest[:]
    while pool:
        nxt = min(pool, key=lambda t: _cost(order[-1], t))
        order.append(nxt)
        pool.remove(nxt)
    improved = True
    while improved:  # 2-opt: reverse any middle stretch that lowers the total cost
        improved = False
        for i in range(1, len(order) - 1):
            for j in range(i + 1, len(order)):
                candidate = order[:i] + order[i:j + 1][::-1] + order[j + 1:]
                if _order_cost(candidate) < _order_cost(order) - 1e-9:
                    order, improved = candidate, True
    return order


# ------------------------------------------------------------------ text


def clock(seconds: float, hours: bool | None = None) -> str:
    s = int(round(seconds))
    if hours is None:
        hours = s >= 3600
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if hours else f"{m + 60 * h}:{sec:02d}"


def starts(durations: list[float], crossfade_s: Fades) -> list[float]:
    """Where each track begins in the mix: every crossfade pulls the next track earlier."""
    xf = fades(crossfade_s, len(durations))
    out, t = [], 0.0
    for i, d in enumerate(durations):
        out.append(max(0.0, t))
        t += d - xf[i] if i < len(durations) - 1 else d
    return out


def tracklist(tracks: list[Track], crossfade_s: Fades) -> list[tuple[float, str]]:
    total = mix_length(tracks, crossfade_s)
    times = starts([t.duration_s or 0.0 for t in tracks], crossfade_s)
    long = total >= 3600
    return [(s, f"{clock(s, long)} {t.title} ({t.catalog_no})") for s, t in zip(times, tracks)]


def description(title: str, theme: str, lane: str, tracks: list[Track], crossfade_s: Fades,
                credits: list[str], disclosure: str = "") -> str:
    parts = [title]
    if theme.strip():
        parts.append(theme.strip())
    parts.append("Tracklist\n" + "\n".join(line for _, line in tracklist(tracks, crossfade_s)))
    unique = list(dict.fromkeys(c for c in credits if c.strip()))
    if unique:
        parts.append("Human layers\n" + "\n".join(unique))
    if disclosure:
        parts.append(disclosure)
    parts.append(f"Nocturna · {lane}" if lane else "Nocturna")
    return "\n\n".join(parts)


# ------------------------------------------------------------------ audio


def build_filter(n: int, crossfade_s: Fades, sample_rate: int = 48000) -> str:
    xf = fades(crossfade_s, n)
    fmt = f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts=stereo"
    parts = [f"[{i}:a]{fmt}[s{i}]" for i in range(n)]
    prev = "s0"
    for i in range(1, n):
        out = f"x{i}"
        parts.append(f"[{prev}][s{i}]acrossfade=d={xf[i - 1]:g}:c1=qsin:c2=qsin[{out}]")
        prev = out
    parts.append(f"[{prev}]alimiter=limit=0.944:level=disabled[out]")  # -0.5 dBFS safety
    return ";".join(parts)


def compile_audio(inputs: list[Path], out: Path, crossfade_s: Fades = DEFAULT_CROSSFADE_S,
                  sample_rate: int = 48000) -> dict:
    """Join the tracks with equal-power crossfades into one 24-bit FLAC."""
    if len(inputs) < MIN_TRACKS:
        raise audio.AudioError(f"a mix needs at least {MIN_TRACKS} tracks")
    args = ["ffmpeg", "-hide_banner", "-nostats", "-y"]
    for path in inputs:
        args += ["-i", str(path)]
    out.parent.mkdir(parents=True, exist_ok=True)
    args += ["-filter_complex", build_filter(len(inputs), crossfade_s, sample_rate),
             "-map", "[out]", "-ar", str(sample_rate), "-c:a", "flac", "-sample_fmt", "s32",
             "-bits_per_raw_sample", "24", "-compression_level", "5", str(out)]
    audio._run(args, timeout=4 * 3600)
    return {"crossfade_s": crossfade_s if isinstance(crossfade_s, (int, float)) else list(crossfade_s),
            "curve": "qsin (equal power)", "sample_rate": sample_rate,
            "format": "flac 24-bit", "limiter_dbfs": -0.5, "inputs": len(inputs)}


# ------------------------------------------------------------------ desk (database side)


def crossfade_of(mix) -> float:
    return DEFAULT_CROSSFADE_S if mix.mix_crossfade_s is None else mix.mix_crossfade_s


def options_of(mix) -> dict:
    return dict(mix.mix_options or {})


def allow_clashes_of(mix) -> str:
    """The reviewer's reason for allowing mixed lanes / key clashes in this mix ('' = not allowed)."""
    return (options_of(mix).get("allow_clashes") or "").strip()


def has_closer(mix) -> bool:
    return options_of(mix).get("closer_crossfade_s") is not None


def fades_of(mix) -> list[float]:
    """Every boundary uses the mix crossfade, except into the closer when one is set."""
    n = len(mix.tracks)
    xf = fades(crossfade_of(mix), n)
    closer = options_of(mix).get("closer_crossfade_s")
    if closer is not None and xf:
        xf[-1] = float(closer)
    return xf


def track_of(release) -> Track:
    """What the fit checks need to know about one release, read from its delivery file."""
    delivery = release.latest_asset("delivery")
    return Track(
        release_id=release.id, title=release.title, catalog_no=release.catalog_no,
        lane=release.lane or "", bpm=release.bpm, key=release.musical_key,
        duration_s=(delivery.duration_s if delivery and delivery.duration_s
                    else float(release.duration_s or 0) or None),
        lra=delivery.loudness_range_lu if delivery else None,
        approved=release.status.value == "approved",
        has_delivery=delivery is not None,
    )


def tracks_of(mix) -> list[Track]:
    return [track_of(r) for r in mix.tracks]


def mix_fit(mix) -> Fit:
    return fit(tracks_of(mix), fades_of(mix), allow_clashes_of(mix))


def human_credits(mix) -> list[str]:
    """Credit lines for every human layer in every track of the mix, de-duplicated, in order."""
    lines: list[str] = []
    for track in mix.tracks:
        for line in human.credits(track.assets):
            if line not in lines:
                lines.append(line)
    return lines


DESCRIPTION_MAX = 4800  # the desk and YouTube cap descriptions at 5000 characters


def compact_credits(mix) -> list[str]:
    """Credits grouped per author and licence, for mixes whose full list would not fit.

    Every author still gets a line; CC BY lines keep the licence and a link to the author's
    Freesound page, so attribution survives the shorter form."""
    groups: dict[tuple, list[str]] = {}
    other: list[str] = []
    for track in mix.tracks:
        for asset in track.assets:
            if asset.kind != "human":
                continue
            prov = asset.provenance or {}
            if prov.get("source_type") == "freesound" and prov.get("author"):
                key = (prov["author"], prov.get("license") or "", bool(prov.get("needs_credit")))
                url = prov.get("source_url") or ""
                ids = groups.setdefault(key, [])
                if url not in ids:
                    ids.append(url)
            elif (line := human.credit_line(prov)) and line not in other:
                other.append(line)
    lines = []
    for (author, lic, needs), urls in groups.items():
        n = f"{len(urls)} sound{'s' if len(urls) != 1 else ''}"
        page = f"https://freesound.org/people/{author}/"
        lines.append(f"{author} via Freesound: {n}, {lic} ({page})" if needs
                     else f"{author} via Freesound: {n} ({lic})")
    return lines + other


def lane_of(mix) -> str:
    """The mix's lane: the one most of its tracks share (all of them, unless clashes are allowed)."""
    lanes = [(t.lane or "").strip() for t in mix.tracks]
    return max(dict.fromkeys(lanes), key=lanes.count) if lanes else ""


def signature(mix) -> list[list[int]]:
    """Which delivery file of which track, in order: a compile is current while this matches."""
    out = []
    for track in mix.tracks:
        delivery = track.latest_asset("delivery")
        out.append([track.id, delivery.id if delivery else 0])
    return out


def stale_reason(mix) -> str | None:
    take = mix.latest_asset("take")
    if take is None:
        return "compile the mix"
    p = take.provenance or {}
    if p.get("source") != "compilation":
        return None  # an uploaded or edited take: the reviewer owns it
    xf = fades_of(mix)
    compiled = p.get("crossfades_s", fades(p.get("crossfade_s", DEFAULT_CROSSFADE_S), len(xf) + 1))
    if p.get("signature") != signature(mix) or compiled != xf:
        return "compile again: the running order, a track or the crossfade changed"
    return None


def approval_blockers(mix) -> list[str]:
    problems = list(mix_fit(mix).blockers)
    if reason := stale_reason(mix):
        problems.append(reason)
    missing = [t.title for t in mix.tracks if not any(a.kind == "human" for a in t.assets)]
    if missing:
        problems.append("tracks without a human layer: " + ", ".join(missing))
    return problems


def auto_description(mix) -> str:
    tracks = tracks_of(mix)
    full = description(mix.title, mix.brief or "", lane_of(mix), tracks, fades_of(mix),
                       human_credits(mix))
    if len(full) <= DESCRIPTION_MAX:
        return full
    return description(mix.title, mix.brief or "", lane_of(mix), tracks, fades_of(mix),
                       compact_credits(mix))


def compile_mix(db, media_root: Path, mix):
    """Crossfade the tracks' delivery files into one take for the mix (then export as usual)."""
    from . import assets  # assets imports models; keep this module importable on its own

    result = mix_fit(mix)
    if result.blockers:
        raise assets.AssetError("fix the mix first: " + "; ".join(result.blockers))
    if not audio.ffmpeg_available():
        raise assets.AssetError("ffmpeg is not installed (run scripts/setup-wsl.sh)")
    crossfade = fades_of(mix)
    inputs, listed = [], []
    tracks = tracks_of(mix)
    times = starts([t.duration_s or 0.0 for t in tracks], crossfade)
    for release, info, start in zip(mix.tracks, tracks, times):
        delivery = release.latest_asset("delivery")
        path = assets.resolve(media_root, delivery.path)
        if path is None:
            raise assets.AssetError(f"delivery file of {release.title!r} is missing on disk")
        inputs.append(path)
        listed.append({"release_id": release.id, "catalog_no": release.catalog_no,
                       "title": release.title, "asset": delivery.id, "sha256": delivery.sha256,
                       "start_s": round(start, 2), "bpm": info.bpm, "key": info.key,
                       "camelot": camelot(info.key)})
    mix.duration_s = int(round(result.length_s))
    n = len(mix.assets) + 1
    dest = (assets.release_dir(media_root, mix)
            / f"take-{n:03d}-compilation-{assets.safe_name(mix.title).lower()}.flac")
    try:
        settings = compile_audio(inputs, dest, crossfade)
    except audio.AudioError as exc:
        dest.unlink(missing_ok=True)
        raise assets.AssetError(str(exc)) from exc
    provenance = {
        "source": "compilation",
        "tracks": listed,
        "signature": signature(mix),
        "crossfade_s": crossfade_of(mix),
        "crossfades_s": crossfade,
        "allow_clashes": allow_clashes_of(mix),
        "settings": settings,
        "tool": "ffmpeg",
        "tool_version": audio.ffmpeg_version(),
    }
    return assets.register(db, media_root, mix, kind="take", path=dest, provenance=provenance,
                           original_name=dest.name)
