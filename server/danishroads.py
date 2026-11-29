"""Denmark's surveyed roads: the carriageway's width from GeoDanmark's road edges, and the Danish lane rule.

Overture and OpenStreetMap rarely give a Danish road's width, so roads.carriageway guessed it from the class and the
lane count. Measured in central Aalborg (2026-11-29, a 1 km square at Nytorv against GeoDanmark): 32 % of the two-way
road length within 1 m of the real kerb-to-kerb width, 52 % too narrow, 17 % too wide; tertiary streets drawn 6.2 m
that are 8.2 m, service roads 4.0 m that are 6.5 m.

GeoDanmark (the state's and the municipalities' common topographic map, CC BY 4.0) surveys every road's centre line
(Vejmidte) and its carriageway's edges (Vejkant) to about 0.1 m in towns. tools/build_dk_roads.py measures each centre
line's width between its edges once and keeps the lines in shards of a z10 tile, in germanroads' format
(<dir>/<x>/<y>.npz), so germanroads.Axes reads them. The shards are read from BNE_DK_ROADS_DIR, else
<cache>/dkroads; no shard, no change (and nothing is asked of any server: the build needs a Datafordeler key, the
game does not).

adjust_specs (after germanroads' in roads._road_specs and roads._bridge_specs) matches each road to the centre line
it runs along (germanroads' MATCH_M, MATCH_DEG, MATCH_SHARE) and takes its width where the map has none of its own (a
mapped width rule or OpenStreetMap's width wins). Unlike Germany's survey (the width driven between parked cars: a
floor in towns), GeoDanmark's edges are the kerbs: the measured width is the carriageway's, in town and out, wider or
narrower than the estimate, and the width measured between the buildings (roads._measured_widths) gives way to it
(surveyed_width). Not on ramps. A roundabout ring takes the measured width only between RING_M.

One-way roads: GeoDanmark draws a divided road's carriageways as centre lines of their own, each between its own
edges, so a one-way road within OWN_AXIS_M of a line takes that line's width. One half of a divided road further
from a single line (the survey kept one line, the map two halves) takes half of it and only where that widens the
half; any other one-way road off its line takes nothing.

Lanes (GeoDanmark has none): a two-way road of LANE_CLASSES without a mapped lane count and without curbside parking
in its width has two lanes from TWO_LANES_M of measured width on, one below it (Vejregler, "Tværprofiler i byer":
two 2.75 m lanes at the least; narrower streets are driven as one shared lane and get no centre line, see
markings._DK). Wider roads keep the map's or the class's count: the width alone does not say whether the room is a
third lane, a cycle lane or parking.

Living streets (SHARED_CLASSES) get no sidewalks where the map does not draw any: a shared surface.

Outside Denmark, without shards: nothing. BNE_DK_ROADS=off turns it off. The sources are in CREDITS.md.
"""
import json
import logging
import math
import os
import threading

import numpy as np
import dmath
import dnp

import germanroads

log = logging.getLogger("earthd.danishroads")

ON = os.environ.get("BNE_DK_ROADS", "on").lower() not in ("off", "0", "false")
VERSION = "dk-roads-v4"
ZOOM = germanroads.ZOOM
BOX = (54.5, 8.0, 57.8, 15.3)   # south, west, north, east: Denmark with Bornholm, so nowhere else looks for a shard
OWN_AXIS_M = 2.5                # m from a one-way road to a centre line that is its own carriageway's
WIDTH_M = (2.5, 40.0)           # a measured width outside this is not taken
LANE_MIN_M = 2.4                # m per lane at least: a width narrower than its mapped lanes need is not taken
TWO_LANES_M = 5.5               # m of carriageway from which a two-way road has two lanes (2 x 2.75 m)
LANE_RULE_MAX_M = 9.0           # m above which the width alone says nothing of the lanes
LANE_CLASSES = {"trunk", "primary", "secondary", "tertiary", "unclassified"}
SKIP = {"raceway", "busway", "cycleway"}
# A Danish living street (opholds- og legeområde, the E49 / E51 zones) is one shared surface from wall to wall:
# no raised sidewalks beside it. Algade in Aalborg was drawn as a cobbled street between two dark asphalt sidewalks
# (the user's screenshot, 2026-11-29). OpenStreetMap's own sidewalk tag still wins.
RING_M = (5.0, 11.0)            # m: the circulatory width a roundabout takes from the survey, between kerbs
SHARED_CLASSES = {"living_street", "pedestrian"}
# the widest carriageway a small road's class takes: beyond it the edges are a yard's, a square's or a car park's
# (central Aalborg: service ways "15.1 m wide" across a parking area), not a road's
CLASS_MAX_M = {"service": 8.0, "living_street": 9.0, "residential": 13.0, "unclassified": 13.0, "track": 6.0}

_lock = threading.Lock()
_state = {"cache": None, "shards": {}, "sig": None}
LOCAL = None                    # (tests: a folder of <x>/<y>.npz read instead; else BNE_DK_ROADS_DIR, <cache>/dkroads)
_UNSET = object()


def configure(cache_dir, fetcher=None):
    """MapData does it in every process that has one; until then only BNE_DK_ROADS_DIR is read."""
    with _lock:
        if _state["cache"] is None:
            _state["cache"] = cache_dir
            _state["sig"] = None


def _dir():
    if LOCAL is not None:
        return LOCAL
    env = os.environ.get("BNE_DK_ROADS_DIR")
    if env:
        return env
    cache = _state["cache"]
    return os.path.join(cache, "dkroads") if cache else None


def signature():
    """What the specs made with these shards depend on: the code's VERSION and the shard set's build stamp
    (manifest.json's "built"; "none" without shards). Part of the road facts' key (roads._road_specs_kept)."""
    d = _dir()
    with _lock:
        got = _state["sig"]
        if got is not None and got[0] == d:
            return got[1]
    built = "none"
    if d:
        try:
            with open(os.path.join(d, "manifest.json"), encoding="utf-8") as fh:
                built = str(json.load(fh).get("built", "unstamped"))
        except (OSError, ValueError):
            built = "unstamped" if os.path.isdir(d) else "none"
    sig = f"{VERSION}:{built}"
    with _lock:
        _state["sig"] = (d, sig)
    return sig


def tiles_over(south, west, north, east):
    """[(x, y)] of the z10 tiles over a box, none outside Denmark."""
    s, w, n, e = max(south, BOX[0]), max(west, BOX[1]), min(north, BOX[2]), min(east, BOX[3])
    if s > n or w > e:
        return []
    x0, y0 = germanroads.tile_of(n, w)
    x1, y1 = germanroads.tile_of(s, e)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def shard(x, y):
    """The shard of tile (x, y), {} none there."""
    d = _dir()
    with _lock:
        got = _state["shards"].get((d, x, y))
    if got is not None:
        return got
    body = b""
    if d:
        try:
            with open(os.path.join(d, str(x), f"{y}.npz"), "rb") as fh:
                body = fh.read()
        except OSError:
            body = b""
    got = germanroads.decode(body)
    with _lock:
        _state["shards"][(d, x, y)] = got
        while len(_state["shards"]) > 32:
            _state["shards"].pop(next(iter(_state["shards"])))
    return got


def axes_for(feats):
    """The Axes round feats' roads, None where there are none (outside Denmark, no shard). Kept on feats."""
    memo = feats.__dict__.get("_dk_axes", _UNSET)
    if memo is not _UNSET and memo[0] == signature():
        return memo[1]
    got = _axes_for(feats)
    feats.__dict__["_dk_axes"] = (signature(), got)
    feats.__dict__.pop("_dk_widths", None)
    return got


def _axes_for(feats):
    ll = np.asarray(feats.lonlat, np.float64)
    if not len(ll) or not np.isfinite(ll).all():
        return None
    s, n = float(ll[:, 1].min()), float(ll[:, 1].max())
    w, e = float(ll[:, 0].min()), float(ll[:, 0].max())
    got = [d for d in (shard(x, y) for x, y in tiles_over(s - 0.001, w - 0.001, n + 0.001, e + 0.001)) if d]
    if not got:
        return None
    lat0, lon0 = (s + n) / 2.0, (w + e) / 2.0
    half = ((e - w) / 2.0 * 111320.0 * dmath.cos(math.radians(lat0)), (n - s) / 2.0 * 110540.0)
    ax = germanroads.Axes(got, lat0, lon0, half)
    return ax if ax else None


def match(ax, lonlat, reach):
    """(line index per sample, -1 none; distance m per sample) of the centre line each of a road's samples runs
    along: germanroads.Axes.match with the distances kept (a one-way road's own carriageway is the line under it)."""
    p = ax.local(lonlat)
    seg = np.diff(p, axis=0)
    L = dnp.hypot(seg[:, 0], seg[:, 1])
    keep = L > 0
    if not keep.any():
        return np.zeros(0, np.int64), np.zeros(0)
    seg, L, p0 = seg[keep], L[keep], p[:-1][keep]
    n = np.maximum(1, (L // germanroads.SAMPLE_M).astype(np.int64))
    k = np.repeat(np.arange(len(seg)), n)
    t = (np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n) + 0.5) / np.repeat(n, n)
    pts = p0[k] + t[:, None] * seg[k]
    dirs = seg[k] / L[k][:, None]
    got = np.full(len(pts), -1, np.int64)
    far = np.full(len(pts), np.inf)
    c = ax._candidates(np.floor(pts / germanroads.CELL_M).astype(np.int64))
    if c is None or not len(c):
        return got, far
    a, d, ln = ax.a[c], ax.dir[c], ax.len[c]
    rel = pts[:, None, :] - a[None, :, :]
    along = np.clip(dnp.vecdot(rel, d), 0.0, ln[None, :])
    off = rel - along[:, :, None] * d[None, :, :]
    dist = dnp.hypot(off[:, :, 0], off[:, :, 1])
    dist[np.abs(dnp.matmul(dirs, d.T)) < dmath.cos(math.radians(germanroads.MATCH_DEG))] = np.inf
    best = np.argmin(dist, axis=1)
    near = dist[np.arange(len(pts)), best]
    ok = near <= reach
    got[ok] = ax.line[c[best[ok]]]
    far[ok] = near[ok]
    return got, far


def surveyed(ax, lonlat, oneway, paired=None):
    """(width m or None, unpaved, halved) of the centre line a road runs along, None where it runs along none.
    halved: half a single line's width, for one half of a divided road (paired: its median m, centre to centre) the
    survey keeps as one line."""
    reach = germanroads.MATCH_M
    if oneway and paired:
        reach = max(reach, min(germanroads.REACH_MAX_M, paired / 2.0 + germanroads.PAIRED_SLACK_M))
    hit, far = match(ax, lonlat, reach)
    n = len(hit)
    ok = hit >= 0
    if not n or ok.sum() < germanroads.MATCH_SHARE * n:
        return None
    a = ax.attrs[hit[ok]]
    widths = a[:, 0][a[:, 0] > 0]
    width = float(np.median(widths)) / 10.0 if len(widths) >= germanroads.MATCH_SHARE * len(a) else None
    unpaved = germanroads._mode(a[:, 2]) == 6
    if not oneway or float(np.median(far[ok])) <= OWN_AXIS_M:
        return width, unpaved, False
    if paired and width is not None:
        return width / 2.0, unpaved, True
    return None, unpaved, False


def walk_streets(feats):
    """Bool per feature: a pedestrian way (class "pedestrian") that is a street (roads.STYLE's "pedestrian"): one that runs
    along a shard's centre line (a gågade or a street open to cars), or a named one: GeoDanmark maps many pedestrian
    streets as paths (Aalborg's Algade is a "Sti"), which the shards leave out. False everywhere without shards."""
    n = len(feats)
    out = np.zeros(n, bool)
    cls = feats.attrs.get("class")
    if not ON or cls is None:
        return out
    idx = [i for i, c in enumerate(cls.tolist()) if str(c) == "pedestrian"]
    if not idx:
        return out
    ax = axes_for(feats)
    if ax is None:
        return out
    memo = feats.__dict__.get("_dk_walk")
    if memo is not None and memo[0] == signature():
        return memo[1]
    names = feats.attrs.get("name")
    for i in idx:
        ll = _line(feats, i)
        if ll is None:
            continue
        hit, _ = match(ax, ll, germanroads.MATCH_M)
        out[i] = bool(len(hit)) and int((hit >= 0).sum()) >= germanroads.MATCH_SHARE * len(hit)
        if not out[i] and names is not None and str(names[i] or "").strip() not in ("", "None", "nan") \
                and BOX[0] <= ll[0][1] <= BOX[2] and BOX[1] <= ll[0][0] <= BOX[3]:
            out[i] = True
    feats.__dict__["_dk_walk"] = (signature(), out)
    return out


def _line(feats, i):
    a = feats.coord_off[feats.ring_off[feats.part_off[i]]]
    b = feats.coord_off[feats.ring_off[feats.part_off[i + 1]]]
    return feats.lonlat[a:b] if b - a >= 2 else None


def _mapped_width(feats, i):
    import roads
    w = roads._rule_value(feats.rules.get("width"), i)
    return w if w is not None else roads._osm(feats, "width", i, *roads.OSM_WIDTH_M)


def surveyed_width(feats, i, sp):
    """The measured width road i (its spec sp) takes from GeoDanmark, None where it takes none (no line, a mapped
    width, a ramp, a ring, half a single line's): roads._measured_widths leaves such a road's width alone."""
    if not ON or sp is None or sp.link or sp.cls in SKIP:
        return None
    ax = axes_for(feats)
    if ax is None:
        return None
    memo = feats.__dict__.setdefault("_dk_widths", {})
    key = (i, bool(sp.oneway), sp.median, sp.lanes)
    if key in memo:
        return memo[key]
    import roads
    got = None
    ll = _line(feats, i)
    if ll is not None and not roads.is_ring(feats, i) and _mapped_width(feats, i) is None:
        r = surveyed(ax, ll, bool(sp.oneway), sp.median)
        if r is not None and r[0] is not None and not r[2] and _fits(r[0], sp, feats, i):
            got = float(r[0])
    memo[key] = got
    return got


def _fits(width, sp, feats, i):
    """A measured width the road can take: in range (its class's too), and not narrower than its mapped lanes need."""
    import roads
    if not WIDTH_M[0] <= width <= min(WIDTH_M[1], CLASS_MAX_M.get(sp.cls, WIDTH_M[1])):
        return False
    lanes = roads._osm(feats, "lanes", i, *roads.OSM_LANES)
    return lanes is None or width >= LANE_MIN_M * int(lanes)


def lane_rule(sp, width):
    """The Danish lane count of a two-way road of measured width without a mapped one (module docstring), else None."""
    import roads
    if sp.oneway or sp.cls not in LANE_CLASSES or sp.link or width > LANE_RULE_MAX_M:
        return None
    drive = width - roads.assumed_parking(sp._replace(width=width))
    return 2 if drive >= TWO_LANES_M else 1


def adjust_specs(feats, specs):
    """specs with GeoDanmark's measured widths and the Danish lane rule where the map says nothing (module
    docstring)."""
    if not ON or not any(sp is not None for sp in specs):
        return specs
    ax = axes_for(feats)
    if ax is None:
        return specs
    import roads
    out = list(specs)
    for i, sp in enumerate(out):
        ring = roads.is_ring(feats, i)
        if sp is None or sp.cls in SKIP or sp.link:
            continue
        if sp.cls in SHARED_CLASSES and sp.sides is None and sp.street is None:
            sp = out[i] = sp._replace(sides=())     # (a shared surface: no sidewalks unless the map draws them)
        ll = _line(feats, i)
        if ll is None or _mapped_width(feats, i) is not None:
            continue
        got = surveyed(ax, ll, bool(sp.oneway), sp.median)
        if got is None or got[0] is None:
            continue
        width, _unpaved, halved = got
        if ring:
            if not RING_M[0] <= width <= RING_M[1]:
                continue            # (a ring's ray through a gap or a wide apron: the ring's own estimate stands)
            out[i] = sp._replace(width=float(width))
            continue
        if not _fits(width, sp, feats, i):
            continue
        if halved and width <= sp.width:
            continue                # (half a single line's: only where it widens the half)
        if sp.median:
            width = roads.dual_cap(sp.median, width)
        new = sp._replace(width=float(width))
        if not halved and sp.kind in roads.BUILT and roads._osm(feats, "lanes", i, *roads.OSM_LANES) is None \
                and not sp.lanes:
            lanes = lane_rule(new, float(width))
            if lanes is not None:
                new = new._replace(lanes=lanes)
        out[i] = germanroads._fit_parking(new)
    return out
