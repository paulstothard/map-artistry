# map-artistry

Artistic topographic and GPX route map generator using OpenStreetMap, satellite imagery, and digital elevation models. Generates high-resolution, stylized region maps and route-overlay maps via a customizable pipeline.

<table align="center">
  <tr>
    <td width="50%">
      <img src="examples/full/iceland-natural.png" width="100%" alt="Iceland - Natural Style">
    </td>
    <td width="50%">
      <img src="examples/full/boston-emerald-necklace-bicycle-adventure-neon_cyber.png" width="100%" alt="Boston Emerald Necklace - Neon Cyber Style">
    </td>
  </tr>
</table>

> **See [EXAMPLES.md](EXAMPLES.md) for a full gallery of example maps across all color schemes and locations.**

## Dependencies

- [just](https://github.com/casey/just) 1.47.0 or newer — command runner (`brew install just` on macOS)
- Python 3
- **Inter font** — required for text rendering on maps

## Getting Started

First, download or clone the repository and switch to the project directory:

```bash
git clone https://github.com/paulstothard/map-artistry.git
cd map-artistry
```

Then proceed with the setup steps below.

## Setup

### 1. Install Inter Font

**macOS:**

```bash
brew install --cask font-inter
```

**Linux:**

```bash
# Download from Google Fonts
wget https://fonts.google.com/download?family=Inter -O inter.zip
unzip inter.zip -d inter
sudo mkdir -p /usr/share/fonts/truetype/inter
sudo cp inter/*.ttf /usr/share/fonts/truetype/inter/
fc-cache -f -v
```

**Windows:**

1. Download Inter from [Google Fonts](https://fonts.google.com/specimen/Inter)
2. Extract the zip file
3. Right-click on each `.ttf` file and select "Install"

**Verify installation:**

```bash
fc-list | grep -i inter
```

### 2. Install Python Dependencies

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 3. Optional: Configure OpenTopography API Key (Recommended)

For country-scale DEM downloads (`cop90`), the project calls the OpenTopography Global DEM API.

The code supports two modes:

- **Personal key** via `OPENTOPOGRAPHY_API_KEY` (recommended)
- **Built-in demo key fallback** (shared and rate-limited)

Get a personal key:

1. Create or sign in to your account at [OpenTopography](https://opentopography.org)
2. Generate an API key in your account/API settings

Set it in your shell (current session):

```bash
export OPENTOPOGRAPHY_API_KEY="your_key_here"
```

Persist it on macOS/Linux (zsh):

```bash
echo 'export OPENTOPOGRAPHY_API_KEY="your_key_here"' >> ~/.zshrc
source ~/.zshrc
```

If `OPENTOPOGRAPHY_API_KEY` is not set, map-artistry falls back to the public demo key supplied by OpenTopography. The demo key is shared across users and can hit daily quota limits.

### 4. Understanding the Workspace Structure

The project separates code from data using two directories:

- **`examples/`** — pre-configured example maps with their configs and outputs (tracked in Git)
- **`user/`** — your personal workspace for creating custom maps (ignored by Git)

Both directories have the same structure: `cache/`, `configs/`, `downloads/`, and `output/`.

**By default, `just` commands use the `user/` workspace.** When you run `just build "City Name" scheme`, all configs, outputs, downloads, and cache files go to `user/configs/`, `user/output/`, `user/downloads/`, and `user/cache/`.

The examples workspace is only used when running `./generate-example-maps.sh`, which sets the workspace to `examples/` automatically.

### 5. Optional: Install Ocean Boundaries Data (Recommended for Coastal Maps)

For coastal regions, the pipeline can add an ocean layer from the **World Seas (IHO Sea Areas)** dataset.

1. Download `World_Seas_IHO_v3.zip` from [marineregions.org/downloads.php](https://www.marineregions.org/downloads.php)
2. Extract the zip
3. Put the extracted files in:

`ocean-boundaries/`

That repo-level path is the required setup and works for both:

- normal maps in the default `user/` workspace
- example-map generation in the `examples/` workspace

You only need one copy of the dataset.

### 6. Optional: Portable Justfile Usage

You can copy [justfile](justfile) elsewhere and point it back to this repository using environment variables:

```bash
# Copy justfile to your custom workspace
cp justfile ~/my-maps/
cd ~/my-maps

# Set the repo location and workspace
export MAP_ARTISTRY_REPO="/Users/yourusername/map-artistry"
export WORKSPACE_DIR="$PWD"

# Now run just commands from your custom location
just build "San Francisco, CA" coral
```

This creates all configs and outputs in your current directory while using the scripts and schemes from the repository.

**Environment variables:**

- `MAP_ARTISTRY_REPO` — path to the cloned repository (defaults to the directory containing justfile)
- `WORKSPACE_DIR` — path to your workspace directory (defaults to `user/` within the repo)

## Usage

### Standard Maps

```bash
# Build a map with default settings (24" × 24" @ 300 DPI, PNG format)
just build "Edmonton, AB" coral

# Build with a different location and color scheme
just build "Vancouver Island, BC" natural

# Build with custom dimensions
just build --width 36 --height 24 "Iceland" river_runs_red

# Build with custom dimensions, DPI, format, and boundary buffer
just build --width 24 --height 24 --dpi 300 --format png --buffer-km 20 "Victoria, BC" natural

# Build with title and subtitle panel
just build --text-title "VICTORIA" --text-subtitle "BRITISH COLUMBIA" "Victoria, BC" natural

# Build with title, subtitle, and custom stats
just build --text-title "SAN FRANCISCO" --text-subtitle "CALIFORNIA" --text-stats "37.77°N||LATITUDE;;122.42°W||LONGITUDE" "San Francisco, CA" coral

# Save output to a custom folder
just build --output-dir my-maps "Edmonton, AB" coral

# List available color schemes
just schemes
```

### Night simulation

`just build-night` simulates a night photograph from directly above by default. You can tilt the camera for a view across the terrain. It uses mapped streetlights and infers additional sources along streets, near building entrances and in surface parking lots. Road class, lane count and local hour influence the number of vehicles. Light pools and camera bloom combine before exposure. The lighting eras and activity levels are artistic scenarios on the current street network.

The relative brightness of side streets and major roads was tuned visually against [NASA’s Edmonton night photograph](https://eol.jsc.nasa.gov/SearchPhotos/photo.pl?frame=12432&mission=ISS026&roll=E) and [San Francisco Bay imagery](https://science.nasa.gov/earth/earth-observatory/san-francisco-region-at-night-82198/). Outside built-up areas the simulation infers fewer streetlights and less local traffic. The renderer runs entirely from map data.

[![Edmonton at night, a 50 km view across the city and surrounding communities](examples/full/edmonton-ab-night-simulation-city.png)](EXAMPLES.md#night-simulation)

**Edmonton, 9 p.m.** The full-city view above uses mixed lighting. The 14 km views below hold the camera and vehicle positions fixed as the lighting technology changes.

| Sodium-dominant | Mixed retrofit | LED-dominant |
| --- | --- | --- |
| [![Central Edmonton, sodium](examples/thumbnails/edmonton-ab-night-simulation-district-sodium.png)](examples/full/edmonton-ab-night-simulation-district-sodium.png) | [![Central Edmonton, mixed retrofit](examples/thumbnails/edmonton-ab-night-simulation-district-city.png)](examples/full/edmonton-ab-night-simulation-district-city.png) | [![Central Edmonton, LED](examples/thumbnails/edmonton-ab-night-simulation-district-led.png)](examples/full/edmonton-ab-night-simulation-district-led.png) |

**Night lights over satellite imagery.** A faint satellite layer brings out the land between the lights. The [Vancouver](examples/night/vancouver-aerial.yaml), [Edmonton](examples/night/edmonton-aerial.yaml) and [Banff](examples/night/banff-aerial.yaml) overlays use the same night scheme. Banff uses warm sodium lighting and sets `map.dem` to `null` so the mountain texture comes entirely from satellite imagery.

| Vancouver Harbour | Edmonton and Anthony Henday Drive | Banff and the Bow River |
| --- | --- | --- |
| [![Vancouver Harbour with bridges across dark water](examples/thumbnails/vancouver-bc-night-simulation-aerial.png)](examples/full/vancouver-bc-night-simulation-aerial.png) | [![Edmonton with different lighting at ring road interchanges](examples/thumbnails/edmonton-ab-night-simulation-aerial.png)](examples/full/edmonton-ab-night-simulation-aerial.png) | [![Warm lights beside the Bow River in Banff](examples/thumbnails/banff-ab-night-simulation-aerial.png)](examples/full/banff-ab-night-simulation-aerial.png) |

**Winter flights over Edmonton.** The [Henday flight](examples/night/edmonton-flight.yaml) and [downtown view](examples/night/edmonton-downtown.yaml) use a digital elevation model to place buildings and lights on the terrain. The [winter view](examples/night/edmonton-winter.yaml) looks straight down across the city. All three use 2% background opacity and light haze. Snow and clouds can be adjusted separately.

| Anthony Henday Drive from the air | Downtown across the river valley | Edmonton after snowfall |
| --- | --- | --- |
| [![Christmas lights on Anthony Henday Drive](examples/thumbnails/edmonton-ab-night-simulation-flight.png)](examples/full/edmonton-ab-night-simulation-flight.png) | [![Downtown Edmonton in winter](examples/thumbnails/edmonton-ab-night-simulation-downtown.png)](examples/full/edmonton-ab-night-simulation-downtown.png) | [![Edmonton from above with snow and scattered clouds](examples/thumbnails/edmonton-ab-night-simulation-winter.png)](examples/full/edmonton-ab-night-simulation-winter.png) |

Imagery © Esri World Imagery and contributors. Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

Explore [all 37 night simulations](EXAMPLES.md#night-simulation), including Vancouver, San Francisco, Cape Town, Banff and Edmonton traffic and time comparisons.

```bash
just build-night "Edmonton, AB"

# Use the framing of the standard region map cached in the examples workspace
WORKSPACE_DIR=examples just build-night --span-km region --exposure 2.5 "Edmonton, AB"

# A 14 km district view with warm streetlights
just build-night --center 53.536,-113.502 --span-km 14 --era sodium_dominant "Edmonton, AB"

# Change --traffic to 2.5 for the same bridge approaches with heavier traffic
just build-night --center 53.532,-113.509 --span-km 1.4 --width 8 --height 5 --traffic 0.15 "Edmonton, AB"
```

**Night configuration.** Use the usual workspace overlay for repeat builds. The [night simulation scheme](schemes/night-simulation/night-simulation.yaml) supplies the defaults. Edit `configs/<location>-night-simulation-overlay.yaml` in your workspace. The matching `-base.yaml` and `-final.yaml` files show the generated defaults and the effective settings for the latest build. The illustrated `night` colour scheme has its own files.

For example, put this in `examples/configs/edmonton-ab-night-simulation-overlay.yaml` to use the whole cached region and brighten Anthony Henday Drive and its ramps.

```yaml
map:
  night_simulation:
    span_km: region
    exposure: 2.5
    led_kelvin: 4750
    saturation: 1.7
    district_metres: 1600
    roads:
      - names: [Anthony Henday Drive, Anthony Henday Drive NW]
        power: 3.2
        ramp_power: 5
        ramp_colours: [orange, warm_white, white, yellow, cool_white]
        colour: orange
        christmas_colours: [red, green, yellow, blue, pink]
```

Then run `WORKSPACE_DIR=examples just build-night "Edmonton, AB"`. Add `--christmas` for one render or set `christmas.enabled` under `map.night_simulation` to keep it on. The [Edmonton overlay](examples/night/edmonton.yaml) includes landmark and neighbourhood lighting as well. You can also use it for a single build with `--lighting examples/night/edmonton.yaml`.

The location overlay overrides the scheme. A file supplied with `--lighting` takes precedence over the location overlay, followed by any options you explicitly pass. Mappings merge recursively and lists such as `roads` and `landmarks` replace the entire list. Earlier flat lighting files still work with `--lighting`.

<details>
<summary>Night command options</summary>

| Option | Effect |
| --- | --- |
| `--span-km` | Ground width in kilometres (default 16). Use `region` with a cached standard boundary to match its framing and 2% inset. |
| `--center LAT,LON` | Centre a numeric span on a specific location. |
| `--lighting FILE` | Optional overlay for one build. The output filename includes the file stem. |
| `--christmas` | Add strings of coloured lights to buildings and configured roads in any lighting era. Off by default. |
| `--background` | Add a map beneath the lights using the existing region cache. Off by default. |
| `--background-opacity` | Override the final map’s `map.night_background_opacity` from 0 to 1 (default 0.02). Lower values make the land and water darker. |
| `--variation` | From 0 to 1.5 (default 1). Controls irregularities in inferred lamp spacing, fixture brightness, replacements, light pools and traffic. At 0, inferred lamps are regularly spaced and vehicles are placed independently without simulated queues. Known pole positions stay fixed. |
| `--haze` | Atmospheric scattering from 0 to 5 (default 1). Above 5 km ground width, dense clusters of lights gradually gain a wider halo. The effect reaches full strength at 40 km and is independent of print DPI. Use 0 to turn off atmospheric glow. |
| `--era` | `sodium_dominant`, `mixed_retrofit` (default) or `led_dominant`. Affects streetlights, parking, buildings, decorative lights and headlights. The mixed scenario uses recognised lamp types and `light:colour` tags where available. |
| `--led-kelvin`, `--spacing` | Typical LED temperature (2700–5000 K, default 4250) and inferred pole spacing multiplier (default 1). A value of 1.5 spaces inferred poles 50% farther apart. |
| `--hour`, `--traffic` | Local activity hour (0–23, default 21) and traffic multiplier (default 1, zero removes vehicles). All hours use nighttime lighting. |
| `--driving-side` | Use `right` (default) or `left` for roads without an OSM `driving_side` tag. |
| `--seed`, `--exposure` | Random seed (42) and camera exposure multiplier (1). Keep both fixed for comparisons. |
| `--width`, `--height`, `--dpi` | Print dimensions in inches and resolution (12 × 12 at 200 DPI). Changing DPI preserves distances between lights. |

</details>

**Traffic lanes.** Vehicles follow OSM one-way directions and stay on the selected driving side on two-way roads. The renderer reads `lanes`, `lanes:forward` and `lanes:backward`. It can also count entries in `turn:lanes` tags. If counts are missing, it estimates lanes from road width or road class. Shared centre turn lanes and ambiguous middle lanes stay clear of through traffic. On a single shared lane, vehicles travel in one direction per segment.

Vehicles travel in groups with open stretches between them. Gaps can span several mapped road segments, and opposing lanes can fill at different times. At mapped signals, simulated red lights encourage queues on the approach. With the same view, hour and seed, increasing `--traffic` adds vehicles while keeping existing ones in place.

**Road close-ups.** At fine resolution you can see paired headlights, forward beams, red taillights and light reflected off vehicle roofs. On major roads, solid lines separate opposing traffic and dashes divide lanes travelling the same way. The renderer estimates the markings and the shape of lane merges, and aims streetlight pools toward the roadway. These details fade into the wider view between 0.55 and 1.6 metres per pixel. To see individual vehicles, render a smaller area or increase the output resolution. This example covers 125 metres of River Valley Road.

```bash
WORKSPACE_DIR=examples just build-night --center 53.531965,-113.51093 \
  --span-km 0.125 --traffic 2.5 --width 10 --height 5 --dpi 120 "Edmonton, AB"
```

**Colour and location.** The same rules apply everywhere. Small groups of older lamps on local streets and parking lots can have a pale green mercury-vapour tint. Height or storey counts suggest where to put red beacons. Mapped runways and taxiways can have white and blue edge lights respectively. A hangar alone adds no airfield lighting.

From 17:00 until midnight, large stadiums and explicitly lit pitches can have white perimeter lights. The mixed and LED scenarios also add colour along large stadium rims, long lit road bridges over water and street-facing signs at mapped entertainment venues. The seed chooses a consistent hue for each installation. The renderer estimates both placement and colour without looking up individual landmarks or event schedules. Feature coverage varies, especially in older caches that lack airfield, tower or sports data.

**Snow, clouds and camera angle.** These settings are independent and off by default. Add any of them to the usual night overlay or a file passed to `--lighting`. For a snowy overhead map with scattered clouds, use

```yaml
map:
  night_simulation:
    snow: {coverage: 0.88, road_clearing: 0.85, frozen_water: 0.24}
    clouds: {coverage: 0.2, density: 0.9}
    camera: {tilt: 0, heading: 0}
```

- Snow brightens the ground under nearby lights. Woods stay darker and roofs pick up snow. `coverage` sets the amount of snow, `road_clearing` controls how much is removed from pavement and `frozen_water` controls the snow response of inland water. Each ranges from 0 to 1. Ocean stays open.
- Cloud `coverage` (0–1) controls how much of the sky tends to fill with clouds. `density` (0–2) changes how much light passes through them. To thin the same clouds, keep the seed and coverage fixed and lower density. Either value at zero disables clouds. The existing `haze` setting is independent.
- For an angled view, try `camera: {tilt: 50, heading: 147}`. Tilt is measured from directly overhead (0–60°). Heading is clockwise from north (0–360°) and applies only when tilted. The camera fits inside the requested map area, so the visible footprint gets smaller at oblique angles. Increase the source span to include more surroundings.
- The experimental angled view needs cached elevation data (`dem.tif` or the configured `map.dem` path) and local map data. Terrain, bridges, buildings and lamps share a depth buffer. Building heights and bridge profiles are estimated where necessary. The existing background, satellite and water settings still control the underlay.
- Clouds and angled views compile small rendering kernels in a temporary folder using a C++17 compiler (`c++` on macOS or Linux). Overhead snow alone uses the usual Python dependencies.

**Christmas lights.** Add `--christmas` to a night build, with or without `--background`. The simulation hangs strings near mapped entrances or along inferred street-facing walls. Some neighbours coordinate colours. At city scale, groups of bulbs merge into a single glow. The default palette favours red and green, with blue, gold and purple accents.

To decorate about 70% of eligible, active buildings with three colours, set the following in the location overlay.

```yaml
map:
  night_simulation:
    christmas:
      enabled: true
      coverage: 0.7
      power: 1
      colours: [red, green, warm_white]
```

`coverage` ranges from 0 to 1 and `power` from 0 to 10. Repeat a colour to give it more weight. Buildings marked `lit=no` and landmarks with their own lighting rules are excluded. Christmas renders have a separate filename so you can keep both versions.

For a string of lights along a road, add `christmas_colours` to its lighting rule. With `--christmas`, the [Edmonton preset](examples/night/edmonton.yaml) cycles through five colours one lamp at a time on each carriageway of Anthony Henday Drive. The sequence follows mapped and inferred poles across adjoining road segments. With `realism: true`, a mapped pole centred between two opposing motorway carriageways can illuminate both roads. Both lamps share the pole’s colour and split its power. Ramps keep their usual lighting.

**Edmonton at Christmas.** The [Christmas preset](examples/night/edmonton-christmas.yaml) groups lamps along both sides of Anthony Henday Drive into five repeating colours at roughly 535 m intervals. About 12% of eligible buildings have short strings of lights. Zoom in on Riverbend to see how the strings follow individual façades.

| Anthony Henday Drive · 29 km | Riverbend · 630 m |
| --- | --- |
| [![Five colours around Edmonton’s ring road](examples/thumbnails/edmonton-ab-night-simulation-christmas.png)](examples/full/edmonton-ab-night-simulation-christmas.png) | [![Short strings of Christmas lights along homes in Riverbend](examples/thumbnails/edmonton-ab-night-simulation-christmas-detail.png)](examples/full/edmonton-ab-night-simulation-christmas-detail.png) |

Imagery © Esri World Imagery and contributors. Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

To render both views using the cached Edmonton data, run

```bash
./generate-example-maps.sh --night --view christmas --force
./generate-example-maps.sh --night --view christmas-detail --force
```

In a copy of the preset, set `christmas.coverage` to `0` to decorate just the ring road. To keep the neighbourhood displays and use ordinary street lighting, replace the `roads` list with `roads: []`.

Omit `christmas_spacing` for individual bulbs. The sequence starts on each continuous carriageway in the view. The usual `power`, `ramp_power` and `colour` settings apply even with Christmas mode off.

**Named roads and interchanges.** The optional [Edmonton preset](examples/night/edmonton.yaml) gives Anthony Henday Drive a warm ring of lights with brighter ramps. To reproduce the 3600 px version using the cached examples workspace, run

```bash
WORKSPACE_DIR=examples just build-night --span-km region --exposure 2.5 \
  --lighting examples/night/edmonton.yaml --led-kelvin 4750 \
  --width 24 --height 24 --dpi 150 "Edmonton, AB"
```

Copy the YAML file to apply the same approach elsewhere. Each entry under `roads` matches complete OSM road names in `names`, ignoring case. List spelling and directional variants separately. `power` multiplies streetlamp output. Optional `ramp_power` follows connected link roads through an interchange, including unnamed ramps. It skips roads tagged `lit=no` and leaves traffic density unchanged. In the mixed scenario, `colour` sets the inferred lamp colour while preserving mapped colours and known lamp types.

With `ramp_colours`, the seed picks a common colour for the connected ramps near each major crossing. Divided carriageways at the same junction share a theme. Ramps without a nearby crossing use the main road colour. These themes are estimates.

`saturation` adjusts the whole photograph (default 1). `district_metres` controls how far similar lighting technologies tend to cluster (default 610 m). Larger values suggest neighbourhoods upgraded together. The simulation does not infer construction dates.

**Landmark lighting.** The [Edmonton preset](examples/night/edmonton.yaml) also shows how to light the Muttart Conservatory and the river-facing walls of Hotel Macdonald. Add an entry under `landmarks` for any building. Place `at: [latitude, longitude]` inside the desired footprint. The renderer skips ambiguous matches, missing buildings and buildings tagged `lit=no`. The optional `label` is for the render log.

- `colours` lists possible colours. The seed chooses one per site and keeps it consistent across zoom levels. Use a single entry such as `[purple]` for a specific occasion. Changing `--seed` also changes traffic and other lighting.
- `power` sets relative output per fixture. `spacing` and `spread` are in metres. Set `spread` to 0 for individual bulbs or increase it for a softer wash over glass.
- `facing` selects walls facing within 60° of a compass bearing (0° north, 90° east). Omit it to illuminate the outer perimeter.

These accents appear from 17:00 until midnight in mixed and LED scenarios. To see both landmarks in one view, use the cached Edmonton data with

```bash
WORKSPACE_DIR=examples just build-night --lighting examples/night/edmonton.yaml \
  --center 53.53774,-113.4835 --span-km 1.62 --led-kelvin 4750 \
  --width 12 --height 9 --dpi 180 "Edmonton, AB"
```

**Night backgrounds.** Add `--background --span-km region` to use the standard map framing. The [night simulation scheme](schemes/night-simulation/night-simulation.yaml) controls satellite imagery, shaded terrain, ocean and inland water separately. The standard map renderer draws these layers first. The simulation then adds the lights. For a close-up, the renderer uses the same geographic bounds as the lights. Detail depends on the resolution of the cached imagery and DEM.

Use the same `<location>-night-simulation-overlay.yaml` for lights and layers. This example keeps the underlay subtle and adjusts the ocean independently of inland water. Use the layer keys in the generated base file, which can include geometry suffixes such as `water__Polygon`. Keep frames and info panels off for alignment.

```yaml
map:
  night_simulation:
    background: true
  night_background_opacity: 0.02
  satellite:
    alpha: 0.48
layers:
  ocean:
    default: {fc: '#112339', alpha: 1}
  water__Polygon:
    default: {fc: '#15304a', alpha: 1}
```

With the background enabled, the default satellite alpha of 0.48 and overall opacity of 0.02 give the imagery about 1% weight. For more visible terrain, raise `map.night_background_opacity` to 0.10. Haze, clouds and snow have separate controls.

Set `map.terrain.visible` to `true` for elevation colours with a cached DEM. An opaque ocean fill hides the satellite image beneath it. After haze and optical blur, open water retains the configured background colour. Mapped bridge decks can still carry lights.

Set `map.night_simulation.realism: true` for patchy haze, mild lens falloff and grain. Nearby blocks share lighting variations, and cached woodland can shade lamps. Traffic and inferred street lighting thin out between settlements. Mapped lamps and roads explicitly tagged as lit keep their lighting.

Large retail and industrial buildings can have bright clusters along their frontages. Parking lights follow the orientation of each lot, and lots without explicit lighting tags dim late at night. These estimates use the same rules in every city. Realism is off by default.

Existing `<location>-night-background-overlay.yaml` files are read before the location overlay.

Background mode uses local data only. It needs the saved region boundary, cached satellite imagery or a DEM, and detailed roads and buildings from the cache or `--osm-file`. It uses the water and ocean GeoPackages when available.

**Data sources.** The renderer checks the region cache for detailed OSM GeoPackages. Where available, it recovers entrance, parking and lighting tags from the matching original OSMnx responses. It reports source coverage and inferred light counts before rendering. Missing entrances are estimated from roads and service lanes. Regions with only Natural Earth layers need detailed OSM data for a night view.

For an offline build, provide a local OpenStreetMap extract covering the view and a small surrounding margin. Use coordinates or a cached centre to avoid geocoding. The reader accepts OSM XML and regional `.osm.pbf` files such as [Geofabrik downloads](https://download.geofabrik.de/).

```bash
just build-night --osm-file alberta-latest.osm.pbf --center 53.536,-113.502 --span-km 14 "Edmonton, AB"
```

For lights alone, the renderer requests missing OSM features through OSMnx when no local extract or adequate region cache is available. It caches responses in `$WORKSPACE_DIR/cache/night-simulation/`. PNGs go to `$WORKSPACE_DIR/output/<location>-night-simulation/` or the corresponding subfolder under `--output-dir`.

**Rebuilding the gallery.** The night gallery uses the `examples/` workspace. The same location overlays apply when rebuilding. [Gallery views](examples/night/gallery.yaml) specify framing and exposure for each comparison. Each comparison also sets its lighting era and the value being compared. It saves originals in `examples/output/` (3600 px wide, or 1800 px for the Christmas detail), 1200 px previews in `examples/full/` and 400 px thumbnails in `examples/thumbnails/`. Existing preview pairs are skipped. Use `--force` to regenerate them from source data.

```bash
./generate-example-maps.sh --night
./generate-example-maps.sh --night --view aerial --force
./generate-example-maps.sh --night --view flight --force
./generate-example-maps.sh --night --view downtown --force
./generate-example-maps.sh --night --view winter --force
./generate-example-maps.sh --night --city edmonton --view city --force
./generate-example-maps.sh --night --city vancouver --era led_dominant --force
./generate-example-maps.sh --night --city banff --osm-file alberta-latest.osm.pbf --force
./generate-example-maps.sh --night --help
```

### Route Maps

Route maps overlay a GPX track on the map and optionally display a stats panel with title, subtitle, and custom metrics.

**Region + GPX route** — the map region is defined by a place name, with the GPX track drawn on top:

```bash
just build-route "Edmonton, AB" ./my-ride.gpx coral

# With a stats panel
just build-route \
  --text-title "EDMONTON LOOP" \
  --text-subtitle "SUMMER TRAINING RIDE" \
  --text-stats "94 KM||DISTANCE;;800 M||ELEV GAIN" \
  "Edmonton, AB" ./my-ride.gpx coral
```

**GPX-derived route** — the map region is derived automatically from the GPX track bounding box, no place name required:

```bash
just build-gpx ./my-ride.gpx coral

# With a stats panel
just build-gpx \
  --text-title "RIVER VALLEY LOOP" \
  --text-subtitle "GPX-DERIVED REGION" \
  --text-stats "64 KM||DISTANCE;;530 M||ELEV GAIN" \
  ./my-ride.gpx coral
```

All settings (boundary padding, DEM source, satellite zoom, layer source) are calculated automatically based on region size. Use `--buffer-km` to override the automatic extra distance added around the region boundary, in kilometers.

### High-resolution satellite imagery

For a large print, use `--satellite-quality high` with the `satellite` scheme. This option works with `just build`, `just build-route` and `just build-gpx`. The default is `standard`.

```bash
just build --satellite-quality high --width 24 --height 24 --dpi 300 "Edmonton, AB" satellite
```

A 24-inch square print at 300 DPI needs 7,200 pixels per side. High quality chooses a source zoom from the map extent and print dimensions, allowing for the usual 2% inset on each edge. The downloader requests aligned subregions from [Esri World Imagery](https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer), assembles them on disk and reprojects the complete image once. Available photographic detail varies by location.

The downloader fetches one subregion at a time, pausing three seconds between requests. It waits longer if the server asks it to. Repeat the same command after an interruption to reuse completed subregions.

The source raster is saved as `satellite-high.tif` beside the standard cache. The finished map and its generated configs have a `-high` suffix. Larger prints need more disk space and rendering memory. The downloader reports the planned dimensions and rejects mosaics over 500 megapixels before downloading imagery.

To get just the satellite image for a saved boundary, use the downloader directly. Omit `--zoom` for automatic selection or specify it to choose the source level.

```bash
venv/bin/python scripts/download-satellite-image.py \
  --geojson user/downloads/regions/edmonton-ab/area.geojson \
  --quality high --width 24 --height 24 --dpi 300 \
  --format png --output user/output/edmonton-imagery.png
```

The assembled satellite image carries the imagery credit at the bottom left. The GeoTIFF also stores it in the `ImageryCredit` tag. When publishing a framed map, keep the credit visible on or alongside the map as described in [Esri’s static map guidance](https://doc.esri.com/en/arcgis-online/latest/reference/static-maps.html).

### Generating All Color Schemes

Generate all 16 color schemes for a region and create a labeled montage for inspection or comparison:

```bash
# Generate all color schemes for Wellington, New Zealand
just build-all-schemes "Wellington, New Zealand"

# Create a montage with automatic layout and scheme labels
# Requires the maps generated by build-all-schemes above
just create-montage user/output wellington-montage.png --cols auto --add-labels true --pattern "wellington-new-zealand-*"

# Or with custom columns and spacing
# Requires the maps generated by build-all-schemes above
just create-montage user/output wellington-4x4.png --cols 4 --spacing 20 --add-labels true --pattern "wellington-new-zealand-*"
```

The `--cols auto` option automatically calculates the optimal grid layout based on the number of images. The `--pattern` option filters which images to include (e.g., `"wellington-new-zealand-*"` for all Wellington maps, `"*-natural"` for all natural scheme maps). You can also generate all schemes for routes:

```bash
# Generate all schemes for a route
just build-all-route-schemes "Boston, MA" downloads/my-route.gpx

# Or for GPX-derived regions
just build-all-gpx-schemes downloads/my-route.gpx
```

### Manifest-Based Montage Script

Use `montage.py` when you want to build a mixed grid of panels (region maps, region+route maps, and GPX-derived route maps) from one CSV manifest.

```bash
# Build a montage from the manifest
./montage.py --manifest montage-manifest.csv

# Dry-run the panel plan without rendering
./montage.py --manifest montage-manifest.csv --dry-run

# Custom layout + output
./montage.py \
  --manifest montage-manifest.csv \
  --cols 3 \
  --spacing-px 24 \
  --canvas-color "#f4f1ea" \
  --final-width-in 36 \
  --final-height-in 24 \
  --final-dpi 300
```

Key options:

- `--manifest`: CSV input file (required)
- `--cols`: grid columns (`auto` or a number)
- `--spacing-px`: spacing between panels
- `--canvas-color`: background color for spacing/letterbox areas
- `--output`: final montage file path
- `--maps-dir`: where intermediate panel renders are written
- `--dry-run`: print plan only

If `--output` is not provided, the script writes to the active workspace output directory as `montage-<run-name>.png`.

### Text Panels

All map types (`build`, `build-route`, and `build-gpx`) support optional text panels with title, subtitle, location, and custom statistics. Use the `--text-title`, `--text-subtitle`, `--text-location`, and `--text-stats` flags to add a styled info panel to your map. Stats use the format `VALUE||LABEL` with `;;` as a separator between multiple stats (e.g., `"94 KM||DISTANCE;;800 M||ELEV GAIN"`).

Route maps can derive distance metrics from the GPX track, while standard maps work well with custom stats like coordinates, elevation, area, or any other relevant information about the location.

### Elevation Profile Scaling

Route elevation profiles use per-route auto scaling by default, so each GPX profile fills the configured profile height. This produces a strong standalone graphic, but it can make flat and mountainous routes look equally dramatic when comparing several maps.

To keep elevation profiles comparable across a set of route maps, add a fixed scale in an overlay config:

```yaml
map:
  elevation_profile:
    scale:
      mode: fixed
      min_m: 0
      max_m: 2800
      clip: true
```

Use `mode: auto` or omit the `scale` block to preserve the default per-route scaling. `mode: fixed` maps `min_m` to the bottom of the profile and `max_m` to the top; `clip: true` keeps out-of-range values within the profile band.

### How Data Is Selected

The map pipeline chooses data sources dynamically from the estimated buffered area (`tier`). This controls DEM source, satellite zoom, and vector layer source.

| Tier      |            Area (km²) | DEM source   | Satellite zoom | Vector layer source |
| --------- | --------------------: | ------------ | -------------: | ------------------- |
| city      |            `< 10,000` | `copernicus` |           `12` | `osm`               |
| region    |    `10,000 - 100,000` | `srtm`       |            `9` | `osm`               |
| country   | `100,000 - 1,000,000` | `cop90`      |            `8` | `natural-earth`     |
| continent |        `>= 1,000,000` | `etopo1`     |            `6` | `natural-earth`     |

Default buffer size also scales by area (`5`, `50`, `100`, `200` km), unless you set `--buffer-km`.

When a build uses detailed OSM layers and an individual layer cannot be downloaded after retries, the standard build recipes retry that layer from Natural Earth when an equivalent is available. Other successfully downloaded layers are kept, so compact maps retain OSM detail while larger or less reliable requests can still complete with simplified fallback data.

Color schemes control layer visibility/opacity and styling in `schemes/*.yaml`. See the Color Schemes section below for details on each scheme. You can always override any defaults via per-location overlay configs.

## Color Schemes

Available color schemes (listed alphabetically):

`blueprint` • `burgundy` • `copper` • `coral` • `glacier` • `lava` • `minimal_white` • `natural` • `neon_cyber` • `night` • `porcelain_ink` • `river_runs_red` • `satellite` • `sepia_vintage` • `slate` • `yellow`

Each scheme controls layer visibility, colors, hillshade, and terrain rendering. See `schemes/*.yaml` for full configuration details.

## Examples

See [EXAMPLES.md](EXAMPLES.md) for the full gallery of example maps across all color schemes and locations.

## Customizing a Map

Each build produces two auto-generated files in your workspace:

- `user/configs/{location}-base.yaml` — full generated config
- `user/configs/{location}-{scheme}-final.yaml` — final merged config (used for rendering)
- `user/configs/{location}-{scheme}-overlay.yaml` — your optional customizations (place here to auto-apply)

Create an overlay file named `user/configs/{location}-{scheme}-overlay.yaml` in your workspace. The build detects it automatically and deep-merges it over the base config to produce the final config.

```bash
# 1. Build the map first to generate the config files
just build "Edmonton, AB" coral

# 2. Copy the current final config as your overlay starting point
cp user/configs/edmonton-ab-coral-final.yaml user/configs/edmonton-ab-coral-overlay.yaml

# 3. Edit it — change whatever you like; leave everything else as-is
vi user/configs/edmonton-ab-coral-overlay.yaml

# 4. Rebuild — the overlay is applied automatically
just build "Edmonton, AB" coral
```

Leaving unchanged keys in the overlay is fine — the merge just keeps the same value. The base config is the raw generated config, while the `-final` file is the scheme-specific rendered config after overlay merging, so it is the better starting point if you want to copy what the map is currently using. The `{location}` is the region name lowercased with spaces and commas replaced by hyphens (e.g. `Edmonton, AB` → `edmonton-ab`).

## Adding New Color Schemes

To create a new color scheme, simply add a new YAML file to the `schemes/` directory. Each color scheme defines styling for all map layers (terrain, hillshade, water, roads, buildings, etc.), including colors, visibility, opacity, line weights, and more.

The easiest approach is to copy an existing scheme file (e.g., `coral.yaml`, `natural.yaml`, `glacier.yaml`) as a starting point, rename it, and modify the colors and settings to your liking:

```bash
# Copy an existing scheme as a template
cp schemes/coral.yaml schemes/my_scheme.yaml

# Edit the new scheme file
vi schemes/my_scheme.yaml

# The scheme is now available immediately
just build "Location" my_scheme
```

The scheme file should contain a YAML structure with `map` and layer-specific settings. For example:

```yaml
map:
  background:
    fc: "#ffffff"
    ec: "#ffffff"
  scheme: my_scheme
  # ... terrain, hillshade, satellite settings
water:
  fc: "#0000ff"
  ec: "#0000ff"
  alpha: 1.0
  # ... other water settings
# ... other layers (waterway, road, building, etc.)
```

After adding your YAML file to `schemes/`, the new color scheme is automatically discovered and can be used in builds without any code changes.

## Project Structure

```text
map-artistry/
  generate-example-maps.sh   # Script to regenerate all example maps
  justfile                   # just task runner recipes
  montage-manifest.csv       # Manifest for montage generation
  montage.py                 # Montage assembly script
  requirements.txt           # Python dependencies

  ocean-boundaries/          # IHO World Seas shapefile data (not included; download separately — see setup instructions)
    World_Seas_IHO_v3.*      # Shapefile components (.shp, .dbf, .prj, etc.)
    LICENSE_IHO_v3.txt

  schemes/                   # Color scheme definitions (YAML)
    blueprint.yaml
    burgundy.yaml
    copper.yaml
    coral.yaml
    glacier.yaml
    lava.yaml
    minimal_white.yaml
    natural.yaml
    neon_cyber.yaml
    night.yaml
    porcelain_ink.yaml
    river_runs_red.yaml
    satellite.yaml
    sepia_vintage.yaml
    slate.yaml
    yellow.yaml

  scripts/                   # Pipeline scripts
    add-image-label.py
    analyze-route-context.py
    calculate-area.py
    create-image-montage.py
    create-pdf-from-images.py
    download-dem.py
    download-geojson.py
    download-osm-layers.py
    download-satellite-image.py
    generate-config.py
    generate-map.py
    geojson_bounds.py
    merge-config.py
    prepare-ocean-layer.py
    redact-gpx-start-end.py
    resize-images.py
    smart-publish-images.py
    validate-geojson.py

  examples/                  # Example maps workspace
    cache/                   # Cached OSM query responses
    configs/                 # Example map config files
    downloads/               # Downloaded data for example maps
    full/                    # Full-resolution rendered maps
    gpx/                     # Example GPX route files
    output/                  # Rendered map outputs
    overlays/                # Overlay images for example maps
    publish/                 # Publication-ready image exports
    thumbnails/              # Thumbnail versions of rendered maps

  user/                      # Your personal workspace
    cache/                   # OSM query cache (safe to delete)
    configs/                 # Your map config files
    downloads/               # Downloaded data for your maps
    output/                  # Your rendered maps
```

## Cache

OSM query responses are cached in your workspace's `cache/` directory (by default `user/cache/`). The `examples/cache/` directory serves the same purpose for the bundled example maps. Both can be deleted at any time to force fresh downloads.

## Author

Created by Paul Stothard.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
