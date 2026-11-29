"""Denmark's surveyed roads (GeoDanmark Vejmidte + Vejkant) as z10 shards for BeamNG.Earth (server/danishroads.py).

    python build_dk_roads.py OUT_DIR --bbox SOUTH,WEST,NORTH,EAST --key-file KEY.txt

GeoDanmark (the state's and the municipalities' common topographic map, CC BY 4.0) surveys every road's centre line
(Vejmidte, 3-D, 0.1 m in towns) and the edges of its carriageway (Vejkant: the kerbs or the edge of the paving). It
has no width attribute and no lane count: the width is measured here, at right angles to each centre line, from the
edge on its left to the edge on its right, every SAMPLE_M, the median taken (junction mouths and missing edges fall
out). A centre line with fewer than MIN_SHARE of its samples between two edges keeps no width.

The data comes from Datafordeler's WFS (GeoDanmarkVektor/GeoDanmark60_NOHIST_GML3), which wants a free API key
(datafordeler.dk, an "IT-system" with an API key; a new key works after about 15 minutes). The key is read from
--key-file or the environment variable DATAFORDELER_APIKEY and is never written to the shards. The box is fetched in
BLOCK_M squares of ETRS89 / UTM 32N; a block's answer is kept in OUT_DIR/_raw (asked once; delete the folder after).

The shards are tools/build_de_roads.py's (OUT_DIR/<x>/<y>.npz: off, dlat, dlon, width in decimetres, lanes 0, surf,
cls, flags, level), so server/germanroads.Axes reads them. cls: CLS below (GeoDanmark's vejkategori); surf: 6 for
"Ubefæstet" (unpaved), else 0; flags 4 for a bridge (niveau). OUT_DIR/manifest.json: when it was built and of what
(server/danishroads.signature: a rebuilt set is new data to the road caches). A second run over another box adds to
the same shards (a line is kept once, by its GeoDanmark id).

Needs pyproj and shapely (the build only, not the game).
"""
import argparse
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_de_roads  # noqa: E402  (tile, simplify: the shards' own)

WFS = "https://wfs.datafordeler.dk/GeoDanmarkVektor/GeoDanmark60_NOHIST_GML3/1.0.0/WFS"
NS_G = "{http://data.gov.dk/schemas/geodanmark60/2/gml3}"
NS_GML = "{http://www.opengis.net/gml/3.2}"
COARSE_M = 10000.0          # m: the squares asked first whether they hold any road
BLOCK_M = 2000.0            # m: a request's square
MARGIN_M = 40.0             # m of edges fetched round a block's centre lines (the rays' reach and a little)
PAGE = 20000                # features a request at most (a fuller box is asked in quarters)
SAMPLE_M = 4.0              # m between a centre line's width samples
REACH_M = 20.0              # m a ray looks for an edge on each side
MIN_SIDE_M = 0.8            # m at least from the centre line to an edge (an edge crossing the line is no kerb)
MIN_SHARE = 0.5             # share of a line's samples that must lie between two edges
WIDTH_M = (2.0, 40.0)
# the edges that bound a carriageway (Vejkant.type); the cycle tracks' and paths' edges are not the road's
EDGE_TYPES = {"Kørevej", "Anden vej"}
# the centre lines kept: Vejmidte.vejmidtetype "Vej" of these trafikart (roads open to cars, and the pedestrian
# streets: flag WALK_STREET)
TRAFFIC = {"Al færdsel", "Motorvej", "Motortrafikvej", "Gågade"}
WALK_STREET = 8
CLS = {"Motorvej": 1, "Motortrafikvej": 2, "Fordelingsrute": 3, "Stor vej": 4, "Mellem vej": 5, "Lille vej": 6,
       "Adgangsvej": 7, "Anden vej": 8, "Indkørselsvej": 9, "Hjulspor": 10}
UNPAVED = 6                 # build_de_roads.SURF "Unbefestigt"


def fetch(layer, box, key, raw_dir):
    """The GML bodies of a layer's features in box (x0, y0, x1, y1 EPSG:25832); cached in raw_dir. A box with PAGE
    features or more is asked as its four quarters (the service's sortBy drops the bbox, so no paging: 2026-11-29);
    a feature over a cut comes twice (the callers keep one)."""
    name = f"{layer}_{box[0]:.0f}_{box[1]:.0f}_{box[2]:.0f}_{box[3]:.0f}.gml"
    path = os.path.join(raw_dir, name) if raw_dir else None
    body = None
    if path is None or not os.path.exists(path):
        q = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": f"gdk60:{layer}",
             "bbox": ",".join(f"{v:.0f}" for v in box) + ",urn:ogc:def:crs:EPSG::25832",
             "count": str(PAGE), "apikey": key}
        for attempt in range(6):
            try:
                with urllib.request.urlopen(WFS + "?" + urllib.parse.urlencode(q), timeout=180) as r:
                    body = r.read()
                break
            except Exception as e:      # (the key is in the URL: never print the exception's URL)
                print(f"  {layer} block retry {attempt + 1}: {type(e).__name__} {getattr(e, 'code', '')}", flush=True)
                time.sleep(5 * (attempt + 1))
        if body is None:
            raise SystemExit(f"{layer}: Datafordeler did not answer (key not active yet? it takes ~15 minutes)")
        if b"FeatureCollection" not in body[:2000]:
            raise SystemExit(f"{layer}: not a feature collection: {body[:200]!r}")
        if path is not None:
            with open(path + ".part", "wb") as fh:
                fh.write(body)
            os.replace(path + ".part", path)
    if body is None:
        with open(path, "rb") as fh:
            body = fh.read()
    if body.count(b"<wfs:member>") < PAGE:
        return [body]
    if box[2] - box[0] < 50.0:
        raise SystemExit(f"{layer}: {PAGE} features in a {box[2] - box[0]:.0f} m box")
    mx, my = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    out = []
    for quarter in ((box[0], box[1], mx, my), (mx, box[1], box[2], my), (box[0], my, mx, box[3]), (mx, my, box[2], box[3])):
        out += fetch(layer, quarter, key, raw_dir)
    return out


def features(bodies, tag):
    """[(attributes {name: text}, [points (k, 3) x y z, ...])] of the GML bodies' features."""
    for body in bodies:
        for el in ET.fromstring(body).iter(NS_G + tag):
            attrs = {c.tag[len(NS_G):]: c.text for c in el if c.text and c.text.strip()}
            geoms = []
            for p in el.iter(NS_GML + "posList"):
                v = np.array(p.text.split(), np.float64)
                if len(v) >= 6 and len(v) % 3 == 0:
                    geoms.append(v.reshape(-1, 3))
            yield attrs, geoms


def measure(line, tree, edges):
    """The carriageway's width (m) along a centre line (k, 2), None where it does not lie between two edges."""
    from shapely.geometry import LineString
    seg = np.diff(line, axis=0)
    L = np.hypot(seg[:, 0], seg[:, 1])
    total = float(L.sum())
    if total < 2.0:
        return None
    d = np.concatenate([[0.0], np.cumsum(L)])
    s = np.arange(min(SAMPLE_M, total) / 2.0, total, SAMPLE_M)
    k = np.clip(np.searchsorted(d, s, side="right") - 1, 0, len(seg) - 1)
    ok = L[k] > 1e-6
    s, k = s[ok], k[ok]
    if not len(s):
        return None
    t = seg[k] / L[k][:, None]
    p = line[k] + t * (s - d[k])[:, None]
    nrm = np.column_stack([-t[:, 1], t[:, 0]])
    got = []
    for q, n in zip(p, nrm):
        sides = []
        for sgn in (1.0, -1.0):
            ray = LineString([q, q + sgn * REACH_M * n])
            best = None
            for j in tree.query(ray):
                it = ray.intersection(edges[j])
                if it.is_empty:
                    continue
                dist = min(math.hypot(x - q[0], y - q[1]) for x, y in _points(it))
                if dist >= MIN_SIDE_M and (best is None or dist < best):
                    best = dist
            sides.append(best)
        if sides[0] is not None and sides[1] is not None:
            got.append(sides[0] + sides[1])
    if len(got) < MIN_SHARE * len(s):
        return None
    w = float(np.median(got))
    return w if WIDTH_M[0] <= w <= WIDTH_M[1] else None


def _points(geom):
    if geom.geom_type == "Point":
        return [(geom.x, geom.y)]
    if geom.geom_type in ("MultiPoint", "GeometryCollection", "MultiLineString"):
        return [pt for g in geom.geoms for pt in _points(g)]
    return list(geom.coords)


def blocks(south, west, north, east):
    from pyproj import Transformer
    to = Transformer.from_crs(4326, 25832, always_xy=True)
    xs, ys = to.transform([west, east, west, east], [south, south, north, north])
    x0, x1 = math.floor(min(xs) / BLOCK_M) * BLOCK_M, math.ceil(max(xs) / BLOCK_M) * BLOCK_M
    y0, y1 = math.floor(min(ys) / BLOCK_M) * BLOCK_M, math.ceil(max(ys) / BLOCK_M) * BLOCK_M
    return [(x, y, x + BLOCK_M, y + BLOCK_M) for x in np.arange(x0, x1, BLOCK_M) for y in np.arange(y0, y1, BLOCK_M)]


def hits(box, key):
    """How many Vejmidte features lie in box (the WFS's resultType=hits: no features sent), None when it cannot say."""
    q = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": "gdk60:Vejmidte",
         "bbox": ",".join(f"{v:.0f}" for v in box) + ",urn:ogc:def:crs:EPSG::25832", "resultType": "hits", "apikey": key}
    for attempt in range(4):
        try:
            with urllib.request.urlopen(WFS + "?" + urllib.parse.urlencode(q), timeout=120) as r:
                head = r.read(4000).decode("utf-8", "replace")
            m = re.search(r'numberMatched="(\d+)"', head)
            return int(m.group(1)) if m else None
        except Exception:
            time.sleep(3 * (attempt + 1))
    return None


def do_block(box, key, raw=None):
    """[(fid, lonlat line, attrs row)] and the count measured of the centre lines whose first point lies in box (one
    process's work: its Vejmidte, the edges round it, the rays)."""
    from pyproj import Transformer
    from shapely.geometry import LineString
    from shapely.strtree import STRtree
    back = Transformer.from_crs(25832, 4326, always_xy=True)
    mid = list(features(fetch("Vejmidte", box, key, raw), "Vejmidte"))
    if not mid:
        return [], 0
    wide = (box[0] - MARGIN_M, box[1] - MARGIN_M, box[2] + MARGIN_M, box[3] + MARGIN_M)
    edges = [LineString(g[:, :2]) for a, gs in features(fetch("Vejkant", wide, key, raw), "Vejkant")
             if a.get("type") in EDGE_TYPES for g in gs]
    tree = STRtree(edges) if edges else None
    out, seen, measured = [], set(), 0
    for a, geoms in mid:
        if a.get("vejmidtetype") != "Vej" or a.get("trafikart") not in TRAFFIC or a.get("status") != "Anlagt":
            continue
        for part, g in enumerate(geoms):
            fid = (a.get("id.lokalId"), part)
            # (a line through several blocks: measured in the one its first point lies in, its edges all there
            # but for the far end of a long one, which the median forgives)
            if fid in seen or not (box[0] <= g[0, 0] < box[2] and box[1] <= g[0, 1] < box[3]):
                continue
            seen.add(fid)
            w = measure(g[:, :2], tree, edges) if tree is not None else None
            lon, lat = back.transform(g[:, 0], g[:, 1])
            ln = build_de_roads.simplify(list(zip(lon.tolist(), lat.tolist())))
            flags = (4 if a.get("niveau") == "Bro" else 0) | (WALK_STREET if a.get("trafikart") == "Gågade" else 0)
            surf = UNPAVED if a.get("overflade") == "Ubefæstet" else 0
            out.append((fid, ln, (int(round(w * 10)) if w else 0, 0, surf, CLS.get(a.get("vejkategori"), 0), flags, 0)))
            measured += bool(w)
    return out, measured


def _job(args):
    return do_block(*args)


def build(out, bbox, key, jobs=1, keep_raw=True):
    """Fetch and measure every block of bbox (jobs processes at once; keep_raw False: nothing cached on disk) and write
    the shards. Blocks of COARSE_M with no centre line at all (the sea) are skipped by a hits query."""
    raw = os.path.join(out, "_raw") if keep_raw else None
    if raw:
        os.makedirs(raw, exist_ok=True)
    os.makedirs(out, exist_ok=True)
    todo = blocks(*bbox)
    if jobs > 1:
        from concurrent.futures import ThreadPoolExecutor
        coarse = {}
        for box in todo:
            c = (math.floor(box[0] / COARSE_M), math.floor(box[1] / COARSE_M))
            coarse.setdefault(c, (c[0] * COARSE_M, c[1] * COARSE_M, (c[0] + 1) * COARSE_M, (c[1] + 1) * COARSE_M))
        with ThreadPoolExecutor(jobs) as ex:
            got = dict(zip(coarse, ex.map(lambda b_: hits(b_, key), coarse.values())))
        keep = {c for c, h in got.items() if h is None or h > 0}
        todo = [box for box in todo if (math.floor(box[0] / COARSE_M), math.floor(box[1] / COARSE_M)) in keep]
        print(f"{len(todo)} blocks of {BLOCK_M:.0f} m with roads ({len(keep)} of {len(coarse)} areas)", flush=True)
    lines = {}
    stats = {"lines": 0, "width": 0}
    t0 = time.time()

    def take(n, res):
        got, measured = res
        for fid, ln, attrs in got:
            if fid not in lines:
                lines[fid] = (ln, attrs)
                stats["lines"] += 1
        stats["width"] += measured
        if (n + 1) % 25 == 0 or n + 1 == len(todo):
            print(f"block {n + 1}/{len(todo)}: {stats} {time.time() - t0:.0f} s", flush=True)

    if jobs > 1:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(jobs) as ex:
            for n, res in enumerate(ex.map(_job, [(box, key, raw) for box in todo], chunksize=1)):
                take(n, res)
    else:
        for n, box in enumerate(todo):
            take(n, do_block(box, key, raw))
    write(out, lines, bbox, stats)


def write(out, lines, bbox, stats):
    shards = {}
    for ln, attrs in lines.values():
        s = shards.setdefault(build_de_roads.tile(ln[0][1], ln[0][0]), [])
        s.append((ln, attrs))
    for (x, y), new in shards.items():
        d = os.path.join(out, str(x))
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{y}.npz")
        rows = _read(path) if os.path.exists(path) else {}
        for ln, attrs in new:           # (a line kept once: by its rounded points, the later build's)
            pts = tuple((round(lat * 1e5), round(lon * 1e5)) for lon, lat in ln)
            rows[pts] = attrs
        off, lat, lon, at = [], [], [], []
        for pts, attrs in sorted(rows.items()):
            off.append(len(lat))
            lat.extend(p[0] for p in pts)
            lon.extend(p[1] for p in pts)
            at.append(attrs)
        a = np.array(at, dtype=np.int32).reshape(-1, 6)
        np.savez_compressed(path,
                            off=np.array(off + [len(lat)], dtype=np.int32),
                            dlat=np.diff(np.array(lat, dtype=np.int64), prepend=0).astype(np.int32),
                            dlon=np.diff(np.array(lon, dtype=np.int64), prepend=0).astype(np.int32),
                            width=a[:, 0].astype(np.uint16), lanes=a[:, 1].astype(np.uint8),
                            surf=a[:, 2].astype(np.uint8), cls=a[:, 3].astype(np.uint8),
                            flags=a[:, 4].astype(np.uint8), level=a[:, 5].astype(np.int8))
    mpath = os.path.join(out, "manifest.json")
    man = {"boxes": []}
    if os.path.exists(mpath):
        with open(mpath, encoding="utf-8") as fh:
            man = json.load(fh)
    man["boxes"] = [b for b in man.get("boxes", []) if b != list(bbox)] + [list(bbox)]
    man["built"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    man["source"] = "GeoDanmark Vejmidte + Vejkant (Datafordeler), CC BY 4.0"
    with open(mpath, "w", encoding="utf-8") as fh:
        json.dump(man, fh, indent=1)
    print("done", stats, len(shards), "tiles", flush=True)


def _read(path):
    """{points: attrs} of a shard on disk."""
    with np.load(path, allow_pickle=False) as z:
        lat, lon, off = np.cumsum(z["dlat"].astype(np.int64)), np.cumsum(z["dlon"].astype(np.int64)), z["off"]
        at = np.column_stack([z[k].astype(np.int32) for k in ("width", "lanes", "surf", "cls", "flags", "level")])
    return {tuple(zip(lat[a:b].tolist(), lon[a:b].tolist())): tuple(int(v) for v in at[i])
            for i, (a, b) in enumerate(zip(off[:-1], off[1:]))}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out")
    ap.add_argument("--bbox", required=True, help="SOUTH,WEST,NORTH,EAST in degrees")
    ap.add_argument("--key-file", help="a file holding the Datafordeler API key (else DATAFORDELER_APIKEY)")
    ap.add_argument("--jobs", type=int, default=1, help="blocks fetched and measured at once (processes)")
    ap.add_argument("--no-raw", action="store_true", help="keep no copy of the GML answers on disk")
    args = ap.parse_args()
    bbox = tuple(float(v) for v in args.bbox.split(","))
    if len(bbox) != 4 or not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        raise SystemExit("--bbox SOUTH,WEST,NORTH,EAST")
    key = os.environ.get("DATAFORDELER_APIKEY", "")
    if args.key_file:
        with open(args.key_file, encoding="utf-8-sig") as fh:
            key = fh.read().strip()
    if not key:
        raise SystemExit("no API key: --key-file or DATAFORDELER_APIKEY")
    build(args.out, bbox, key, args.jobs, not args.no_raw)


if __name__ == "__main__":
    main()
