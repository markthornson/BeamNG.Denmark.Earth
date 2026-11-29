# Denmark: measured road widths, lane rule and markings

Denmark had no country rules: road widths were the class defaults or guesses, and markings were the generic white
style. This adds three things, modelled on Germany's surveyed roads (`server/germanroads.py`).

## What changes

| Part | Behaviour |
| --- | --- |
| Width | A road without a mapped width takes the carriageway width measured between GeoDanmark's road edges (kerb to kerb), in town and out, wider or narrower than the estimate. A mapped width (Overture rule or OpenStreetMap `width`) still wins. Not on ramps. A roundabout ring takes the measured width only when it lies between 5 and 11 m (before, rings were 2.3 m too narrow at the median and only one in five was within 1 m; now one in two). |
| Buildings | The width measured between buildings no longer overrides a GeoDanmark width, and the wall clearance cap shrinks the sidewalks instead of the carriageway. |
| One-way roads | A one-way road takes the centre line under it (within 2.5 m). One half of a divided road next to a single surveyed line takes half of it, and only where that widens the half. |
| Yards and squares | A measured width above the class's limit (service 8 m, living street 9 m, residential and unclassified 13 m) is a yard's or a square's and is not taken. |
| Living streets | A living street without mapped sidewalks is one shared surface: no generated sidewalks beside it. |
| Pedestrian streets | A pedestrian way (gågade) that runs along a GeoDanmark road centre line, or is named (GeoDanmark maps many as paths: Algade), is drawn as a paved street from wall to wall (3 to 14 m, 6 m where no walls measure it), without sidewalks, markings or traffic. Other pedestrian ways stay undrawn, as before. |
| Lanes | GeoDanmark has no lane counts. A two-way trunk to unclassified road without a mapped count has two lanes from 5.5 m of driving width, one below, and keeps the class's count above 9 m. Town streets (residential, living street, service) keep no count: their width decides the centre line. |
| Markings | `markings._DK`: white, 0.10 m lines, 5 m / 10 m dashes out of town and 2.5 m / 5 m in town, 0.15 m lane lines and 0.30 m edge lines on motorways, no centre line under 5.8 m. Written from the Danish marking rules as remembered and still to be checked against the current edition. |

## Building the data

`--jobs N` fetches and measures N blocks at once and skips 10 km squares without roads (the sea); `--no-raw` keeps no GML on disk. Copenhagen's centre (about 38,000 lines) took 3 minutes with 8 jobs, Aarhus (about 42,000 lines) 2 minutes with 10.

The game does not download GeoDanmark. `tools/build_dk_roads.py` reads Vejmidte and Vejkant from Datafordeler's WFS
once per area (free API key from datafordeler.dk; a new key works after about 15 minutes), measures each centre
line's width and writes z10 shards in `germanroads`' format:

```
pip install pyproj shapely
python tools/build_dk_roads.py OUT_DIR --bbox 57.040,9.905,57.056,9.933 --key-file KEY.txt
```

The server reads the shards from `BNE_DK_ROADS_DIR`, else `<cache>/dkroads`. `OUT_DIR/_raw` holds the downloaded GML
and can be deleted after the build. `manifest.json`'s build stamp is part of the road facts' key, so a rebuilt set is
picked up. `BNE_DK_ROADS=off` turns the whole thing off; without shards nothing changes.

## Measured: central Aalborg

A 1 km square at Nytorv (57.0480, 9.9190), the server's own specs (town land cover, widths between buildings on)
sampled every 6 m against GeoDanmark's edges, 1,838 samples on roads within 2 m of a surveyed centre line:

| | Before | After |
| --- | --- | --- |
| within 1 m of the real width | 25 % | 64 % |
| within 0.5 m | 13 % | 53 % |
| too narrow by over 1 m | 47 % | 26 % |
| too wide by over 1 m | 28 % | 10 % |
| median error | 2.0 m | 0.4 m |

By class, share within 1 m after (before): residential two-way 67 % (27 %), one-way 85 % (28 %); tertiary two-way
70 % (17 %); secondary two-way 68 % (41 %); living street one-way 80 % (68 %); service two-way 31 % (23 %).

What is left: a road's width changes along it and one median stands for the whole line; 43 % of the centre lines
have no width (no edge on one side: yards, paths, junction stubs); OpenStreetMap widths that disagree with the survey
still win; service ways often run through yards.

## Limits

- Heights are not taken from GeoDanmark: the terrain is already the Danish height model (through Mapterhorn) and road
  heights matched within 0.5 m on 96 % of the length.
- Roads missing from the map are not added (4 % of the car road length in the square).
- Roundabouts and junction shapes are untouched.
- Vejkant is kerb to kerb: curbside parking and painted cycle lanes are inside the width.
