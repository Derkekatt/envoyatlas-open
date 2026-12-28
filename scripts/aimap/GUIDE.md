# EnvoyAtlas AI map workshop – guide for AI models

You are making a Diplomacy map for EnvoyAtlas. This program does the mechanical
work: border image, regions, coasts, connections, canals, supply centres,
approval, a starting setup and a test start in the game engine. **You make the
decisions**: area, period, regions, names, seas, supply centres, nations,
colours and starting units. Read this file once; afterwards work from the
command output.

## Ground rules

- **Never change the user's own maps.** `copy` works on a copy; `install` only
  ADDS a new map and setup to the user's PC map workshop, after a backup.
- Builds run in a throwaway workshop inside the project folder.
- If the request is unclear (area, period, number of players), ask the user.
  Otherwise choose sensible defaults and say what you chose.
- Names: English unless the user asks otherwise. Historical maps use names of
  the period ("Gallia", "Ottoman Empire"), modern maps today's names.
- Write sources in `references` and your decisions in `notes`: the next AI
  (and the user) read them.

## Running it

From the repository folder (Windows):

    .venv\Scripts\python.exe scripts\aimap <command> ...

Projects live in `%LOCALAPPDATA%\EnvoyAtlas\KI-kartverksted\projects\<name>\`.
A project is named by its folder name (or a full path).

## The core process

1. **Understand the request**: area, year or period, number of players
   (5–10 is usual), anything the user insists on.
2. **Find the borders** (reference material):
   - Today: `ne/countries` (`c:` refs) and `ne/provinces` (`p:` refs).
   - History: `hist/<year>` (`h:` refs); `sources` lists the snapshot years.
     Take the nearest year and check it with
     `find hist/<year> --bbox W S E N`.
   - The snapshots are coarse and sometimes wrong for a given year. Research
     the period on the web (e.g. "<state> borders <year>", Wikipedia articles
     on provinces, treaties, campaign maps) and correct with `poly:`, `box:`,
     `@CODE` carving, or split a state with `within` + `seeds` (get seed
     points for historical towns with `find ne/places <town>`). A GeoJSON you
     find on the web can be saved in the project folder and used as
     `"history": "file:borders.geojson"`.
   - Many small states (the Holy Roman Empire, Italy before 1860): no
     dataset has them. Trace a freely licensed historical map image into a
     `file:` GeoJSON: georeference it from town dots, split it into colour
     areas, name them from OpenHistoricalMap, and split big states with
     seeds. A worked example with all its scripts is
     `projects\hre-1789\trace\` (README.txt there); it took 100 nations.
   - Where sources are silent, fill in with judgement: plausible borders that
     also play well. Note what you guessed in `notes`.
3. **Plan the board** (rules of thumb, classic Diplomacy in brackets):
   - land regions ≈ 7–9 per nation (8.6); seas ≈ 40–60 % of the land regions;
   - supply centres ≈ 4.5–6 per nation (4.9), about half of them neutral at
     the start; victory = more than half (set automatically);
   - regions matter for play, not for area: split dense, important areas
     finely; deserts, tundra and jungle can be large;
   - every region should have 3+ neighbours; avoid tiny regions (geo warns),
     thin necks, and land regions that reach two seas on opposite sides
     unless you want separate coasts (like Spain or Bulgaria).
4. **Write `spec.json`** (see «The spec») and loop `geo <project>` until it
   has no errors and `build\preview.png` looks right (it shows region codes).
5. **`build <project>`**: the workshop's own code finishes the map and the
   setup, and GoDip starts the setup like a party with pre-placed units.
   Read the report: separate coasts, islands, balance, colours, warnings.
   Look at `out\setup-preview.png`.
6. **Balance loop**: change nations, SCs and units, then `balance` (seconds);
   when it looks right, `build --skip-geo` makes the setup and tests it.
7. **`install <project>`**, then tell the user the map's name, what it has,
   what you were unsure of, and that it is in the PC map workshop's list
   (desktop shortcut «EnvoyAtlas Kartverksted»), ready to open and edit.

## The spec

`spec.json` (one region per line; `new` writes a template, `new X --example
africa`, `rome-100` or `north-america` copies a finished example):

| field | meaning |
|---|---|
| `name`, `description` | map name (≤100 chars) and text shown in the map list; credit the sources |
| `references`, `notes` | free text lists/strings for people and the next AI |
| `sources` | `countries` (`ne/countries` or `ne/countries-10m`), `provinces` (`ne/provinces`), `land` (`ne/land`/`ne/land-10m`; follows countries by default), `lakes` (`ne/lakes` default, `ne/lakes-10m`, `""`), `history` (`hist/<year>` or `file:<path>`) |
| `frame` | `{"bbox": [W, S, E, N]}` in degrees; default: all land regions plus `margin_km` |
| `margin_km` | 300, or `[left, right, bottom, top]` |
| `projection` | `{"lon0", "lat0"}`; default: the frame's centre (Lambert equal-area) |
| `km_per_px`, `max_side_px` | scale; default makes the longest side `max_side_px` (2600) |
| `min_island_km2` | land pieces smaller than this become water (default ≈ 300 px) |
| `land` | `CODE: [name, ref, ref...]` or `CODE: {"name", "area", "within", "seeds", "sc"}` |
| `seas` | `CODE: [name, [lon, lat], ...]` (seed points) or `{"name", "seeds", "area"}` |
| `offmap` | `{"names": [[name, lon, lat]], "water": [[lon, lat]]}` |
| `canals` | land region codes whose coasts become one (fleets pass through) |
| `straits` | `{REGION: ref or [refs]}`: water that belongs to a land region (Denmark, Constantinople) |
| `coast_names` | `{REGION: {SEA: "North"}}` for regions with separate coasts |
| `supply_centres` | the NEUTRAL SCs (home centres are added from the nations) |
| `nations` | `"Name": {"color": "#rrggbb", "homes": {CODE: unit}, "territory": [CODE], "units": {CODE: unit}}` |
| `setup` | `{"name", "description"}` of the starting setup |

Codes: `A`–`Z`, `0`–`9`, `_`, 1–10 characters, starting with a letter. Short
mnemonic codes (`MOR`, `GAL`, `NTH`) keep everything readable.

## Area refs

| ref | means |
|---|---|
| `c:FRA` or `c:France` | a country of `sources.countries` (ADM0_A3 code, ISO code or name); `c:SEN+GMB` joins two |
| `p:DZA/Oran,Tlemcen` | provinces of country DZA (real name first, then other spellings); kept inside the country's outline |
| `p:DZA/*` | the provinces of DZA that no other `p:DZA/...` ref names (the rest) |
| `h:Roman Empire` | a state in `sources.history`; `h:#314` an unnamed one (as `find` shows it); `h:A+B` joins |
| `hs:France` / `hp:X` | every shape whose SUBJECTO / PARTOF is France / X (colonies, vassals) |
| `h@1815:Prussia` | a state from another snapshot year |
| `box:W S E N` | a lon/lat rectangle |
| `poly:lon lat, lon lat, ...` | your own polygon (3+ points) — for borders you researched |
| `circle:lon lat km` | a circle |
| `@MOR` | the pixels region MOR has *at this point* (regions are painted in spec order) |
| `land`, `all` | all land / the whole frame |

Combine left to right with ` & ` (intersection) and ` - ` (minus); the spaces
are required: `"box:-20 15 -8.66 27.6667 & @MOR"`, `"c:EGY - p:EGY/Shamal Sina'"`.
A list of refs is a union.

How a land region gets its pixels:
1. Its `area` is painted (clipped to the coastline). Later regions paint over
   earlier ones: put a carve-out after the region it cuts from.
2. Regions with the same `within` share that shape: the land in it nobody
   painted is split by growing from each region's seeds and painted pixels
   (nearest through land). Regions made only of `p:XXX` refs share country
   XXX the same way, which fills gaps between province and country outlines.
   Smaller shapes are shared first, so `within: "p:USA/Michigan"` (split by
   seeds) keeps all of Michigan before the rest of the USA fills gaps.
   A seed must lie on land inside the shape and not in another region's paint.
3. Land left inside the play area (all areas and `within` shapes) joins the
   nearest region; other land is off-map (grey, impassable). Narrow off-map
   strips join their neighbours; pieces under `min_island_km2` become water.
4. A region keeps its largest piece. Islands need their own region (the
   report warns when a big piece is dropped).

## Seas, off-map areas and lakes

- Seas grow from their seed points through water (nearest wins), so seeds
  decide the borders: two seeds per long sea, placed in its middle. `area`
  refs paint a sea first for straight borders.
- `offmap.water` seeds claim water for nobody (a gulf you do not want to play).
- Water with no seed: at the frame's edge it joins the nearest off-map area;
  enclosed water (a lake) becomes land of the regions around it. A lake you
  want to play needs a sea seed (Great Lakes, Caspian, Lake Victoria).
- Lakes come from `sources.lakes` (`ne/lakes`, default; `ne/lakes-10m` has
  more; `""` for none): Natural Earth's land and provinces include lakes, so
  they are cut out first. `find ne/lakes Superior` shows a lake and a point
  inside it. Lakes that only touch each other through rivers are separate
  seas: connect them with a canal region (the Erie Canal, the Soo Locks).
- Off-map areas get names from `offmap.names` (the first point inside wins),
  otherwise automatically (warning) from the historical source, then today's
  countries. Every name must be unique (also against regions).

## Coasts, separate coasts and canals

The workshop decides coasts: a land region touching a sea is a coast. When its
coastline is broken into parts (by other regions or off-map land), each part
is a **separate coast** (like Spain). The build names them by compass
(North, South, East, ...) unless `coast_names` says `{"SIN": {"LEV": "North"}}`.
A fleet in such a region must say which coast: `"F@LEV"`.

`canals: ["CAI"]` joins all coasts of a region into one: fleets pass between
its seas (Suez, Kiel, the Bosporus). Use it for real canals and straits, or
where separate coasts would only be a nuisance.

`straits: {"DEN": "box:9.5 54.5 13 57.5"}` gives the water in that area to a
land region: an **amphibious region**, like Denmark or Constantinople on the
classic board. The water is still drawn as water, armies and fleets both use
the region, islands inside it belong to it, and the seas on each side no
longer touch there. Use it when two seas must only be connected *through* the
land region. Make the area reach from shore to shore: a gap of one pixel keeps
the seas as neighbours (`geo` warns about very short contacts, and
`region <project> <SEA>` lists them). Usually combine it with `canals`, so the
region has one coast. In a copied map (`base`) the user does the same with
«Slå sammen land og sjø» in step 2.

## Nations and starting units

`"Egypt": {"color": "#e0559b", "homes": {"ALX": "F", "CAI": "A", "UEG": "A"}, "territory": ["SIN"]}`

- `homes`: home centres; each is also a start SC and owned territory.
  The unit is `A` (army), `F` (fleet), `F@SEA` (fleet on the coast by SEA)
  or `""` (no unit).
- `territory`: extra land owned at the start (no SC); it gets the colour.
- `units`: extra units outside the homes, e.g. `{"LVN": "A"}`.
- `id`: optional; otherwise made from the name.

Choosing them:
- The real powers of the area and period; spread around the board.
- 3 home centres each (4 for a dominant power only if the board balances it).
- Fleets in coastal homes facing seas they will use; armies inland and on
  land fronts; landlocked nations get armies only.
- Colours: distinct from each other and from the neutral land (#ece0bd
  light theme, #4b4632 dark) and the sea; tied to the nation when there is a
  tradition (France blue, Britain red/pink). The report checks colours and
  suggests free ones. With more than 20 nations no palette keeps them all
  apart: the report then compares only nations whose homes are at most 3
  moves apart; give neighbours the biggest differences (50+ at 1 move).

## What a balanced setup looks like

The report shows, per nation: homes, armies/fleets, its **neutral share**
(neutral SCs nearer to it than to anyone), **neutral SCs within 2 moves** and
its **nearest rivals** in moves. Aim for:
- neutral share within about ±40 % of the average;
- 2+ neutral SCs within 2 moves for every nation (growth in year one);
- home centres not touching another nation's homes, unless the two are meant
  as rivals and others have a similar early neighbour;
- corner nations safer, centre nations with more options — not one nation
  with both.

## Commands

| command | what it does |
|---|---|
| `guide [--full]` | the command list (`--full` prints this file) |
| `new NAME [--example africa\|rome-100\|north-america] [--title T] [--force]` | a project folder with spec.json |
| `sources` / `fetch DATASET...` | what is cached / download (also automatic on first use) |
| `find DATASET [TEXT] [--country XXX] [--bbox W S E N] [--limit N]` | refs, names, km² and a point inside, largest first |
| `find ne/places Istanbul` | a town's lon,lat today (good seed points and SC sites) |
| `region PROJECT CODE...` | a region's army neighbours and fleet moves per coast (after `build`; after `geo` only the border lengths) |
| `geo PROJECT` | borders only (≈10–30 s): `build\borders.png`, `build\preview.png`, warnings |
| `build PROJECT [--skip-geo]` | everything (≈30–60 s): `out\*.envoyatlas-map.zip`, `out\setup.json`, `out\report.txt`, `out\setup-preview.png` |
| `balance PROJECT` | balance and colour report for the CURRENT spec on the last build's connections: try nations and SCs in seconds, without a rebuild (rebuild after border, canal or coast changes) |
| `maps` | maps in the user's PC map workshop (read only) |
| `copy MAP PROJECT` | a project from a COPY of a PC workshop map (`MAP` = name or ID) |
| `install PROJECT` | backup, then add the map and setup to the PC map workshop |

`find` output, one line per feature: `ref | name | type | km² | lon,lat` —
copy the ref straight into the spec.

## Errors and what to do

| message | do |
|---|---|
| `p:XXX/Name: no such province; near: ...` | use a suggested name, or `find ne/provinces --country XXX` |
| `c:Xyz: no such country` / `h:...: nothing in ...` | `find` with part of the name |
| `seed ... is not on land inside its 'within' shape` | move the seed (look at preview.png, or `find --bbox`) |
| `seed ... lies in X's painted area` | move it, or remove the overlap |
| `X ended up empty` | a later region painted over it, or its area is outside the frame |
| `a separate piece of N km² ... was dropped` | an island or exclave: give it its own region, or accept |
| `X and Y touch along only N px near lon, lat` | they may or may not be neighbours: widen, or separate them with a `circle:lon lat km` painted by a third region later in the spec (a four-corners point) |
| `X is very small` | merge it or make it bigger (or raise `max_side_px`) |
| `X is so thin that it is all border line` | make it wider (or raise `max_side_px`) |
| `off-map area ... was named ... automatically` | add `[name, lon, lat]` to `offmap.names` (period names, not today's countries) |
| `off-map area 'X' is called 'X 2' because the name is taken` | rename the region or the off-map area |
| `regions lost in the import` | the region is too small or thin for the import |
| `X has separate coasts; write one of F@...` | choose the sea for the fleet |
| `the workshop refused ...` (often Norwegian) | read it: the site's own check (SC, terrain, names) |
| `approval («Fullfør») failed` | the JSON lists the problem regions; usually geometry: fix and rerun |

## An existing map (a copy)

`maps` lists the user's maps; `copy "Map name" myproject` exports a copy and
prints region codes made from the names. Its spec has `"base"` instead of
`land`/`seas`: you can change `name`, `description`, `supply_centres`,
`canals`, `coast_names`, `nations` and `setup`, then `build` and `install`
(the result is a new map, e.g. «Map name (AI)»). Borders cannot be changed
this way: the user does that in the workshop, or you rebuild from scratch.

## Saving tokens

- Use `find` with `--country`, `--bbox`, a text filter and `--limit`.
- Use `region PROJECT CODE` to see neighbours instead of opening files.
- Do not open `labels.json`, `graph.json` or the database; use command
  output and `out\report.txt`.
- Look at the preview pictures (≤1800 px) after border changes, not every run.
- `build --skip-geo` when only nations, SCs or coasts changed.
- Keep the spec one line per region (the program writes it like that).

## Files in a project

| file | |
|---|---|
| `spec.json` | the description you edit |
| `build\borders.png` | the black-and-white border image the workshop imports |
| `build\preview.png` | check picture with region codes |
| `build\labels.npy`, `labels.json` | region per pixel, region table (for the program) |
| `build\graph.json` | the finished map's connections in codes |
| `build\workshop\` | the throwaway workshop database |
| `out\<map>.envoyatlas-map.zip` | the map package with the setup (can also be uploaded on envoyatlas.site by an administrator) |
| `out\setup.json`, `out\report.txt`, `out\setup-preview.png` | setup, report, picture |
| `installed.json` | what `install` added, with the backup's name |

## Licences

Natural Earth is public domain. historical-basemaps (André Ourednik) is
GPL-3.0: say «Borders from historical-basemaps (A. Ourednik, GPL-3.0)» in the
description of maps built on it.
