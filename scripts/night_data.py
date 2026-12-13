"""Load detailed OpenStreetMap features for a metric, city-scale night view."""

import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

import geopandas as gpd
import pandas as pd
import pyogrio
import requests
from pyproj import CRS, Transformer
from requests.exceptions import RequestException
from shapely.geometry import box

# The standard GeoPackages retain fewer attributes. Read what is available
# without upgrading or invalidating a workspace's existing layer cache.
LAYERS = {
    "highway": {"highway": True},
    "building": {"building": True},
    "landuse": {"landuse": ["residential", "commercial", "retail", "industrial"]},
    "water": {"natural": "water"},
    "pois": {"amenity": ["parking", "casino", "cinema", "nightclub", "theatre"], "entrance": True},
    "special": {
        "aeroway": ["runway", "taxiway"],
        "man_made": ["tower", "mast", "chimney"],
        "leisure": ["stadium", "pitch"],
    },
}
COLUMNS = {
    "element",
    "id",
    "geometry",
    "highway",
    "name",
    "lanes",
    "lanes:forward",
    "lanes:backward",
    "lanes:both_ways",
    "turn:lanes",
    "turn:lanes:forward",
    "turn:lanes:backward",
    "turn:lanes:both_ways",
    "junction",
    "driving_side",
    "oneway",
    "lit",
    "lamp_type",
    "light:method",
    "light:colour",
    "bridge",
    "aeroway",
    "width",
    "surface",
    "height",
    "building:levels",
    "man_made",
    "leisure",
    "tunnel",
    "covered",
    "access",
    "service",
    "building",
    "landuse",
    "amenity",
    "parking",
    "entrance",
}


def height_metres(height, levels=None):
    """Use metric heights, explicitly tagged feet, or a rough storey estimate."""
    value = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(m|ft|')?", str(height).strip())
    if value:
        return float(value[1]) * (0.3048 if value[2] in ("ft", "'") else 1)
    return float(levels) * 3 if str(levels).isdigit() else 0


def cached_details(cache, polygon):
    """Recover only the original OSMnx responses for this exact region query."""
    import osmnx as ox

    # Use the same polygon subdivision and query encoding as OSMnx 2.0.4.
    # Resolve keys locally so a missing optional file never triggers a request.
    paths = []
    for coords in ox._overpass._make_overpass_polygon_coord_strs(polygon):
        for tag in ("building", "amenity"):
            query = ox._overpass._create_overpass_features_query(coords, {tag: True})
            url = (
                requests.Request(
                    "GET", ox.settings.overpass_url + "/interpreter", params={"data": query}
                )
                .prepare()
                .url
            )
            source = cache.parent / ox._http._resolve_cache_filepath(url).name
            if source.is_file():
                paths.append(source)
    doors, attributes = {}, {}
    for path in paths:
        # Filter once per raw response. Some original files exceed 300 MB.
        detail = cache / f"{path.stem}-{path.stat().st_mtime_ns}-v2.json"
        if not detail.exists():
            cache.mkdir(parents=True, exist_ok=True)
            with path.open() as stream:
                elements = json.load(stream)["elements"]
            small = []
            for item in elements:
                tags = item.get("tags")
                if not tags:
                    continue
                if item["type"] == "node" and "entrance" in tags:
                    small.append([item["id"], item["lon"], item["lat"], tags["entrance"]])
                elif item["type"] != "node" or "lit" in tags:
                    # Retain height data only for potential beacons. Most
                    # ordinary buildings need no additional cache entry.
                    height = tags.get("height")
                    levels = tags.get("building:levels")
                    tall = (height or levels) and height_metres(height, levels) >= 90
                    stadium = tags.get("leisure") == "stadium"
                    if tall or stadium or "parking" in tags or "lit" in tags:
                        small.append(
                            [
                                item["type"],
                                item["id"],
                                tags.get("parking"),
                                tags.get("lit"),
                                height if tall else None,
                                levels if tall else None,
                                "stadium" if stadium else None,
                            ]
                        )
            del elements
            with NamedTemporaryFile("w", dir=cache, delete=False) as temp:
                json.dump(small, temp)
            Path(temp.name).replace(detail)
        for first, second, *values in json.loads(detail.read_text()):
            if isinstance(first, int):
                doors[first] = (second, *values)
            else:
                attributes[first, second] = values
    return doors, attributes


def enrich(layers, cache, polygon, bbox):
    doors, attributes = cached_details(cache, polygon)
    for key in ("building", "pois"):
        frame = layers.get(key)
        if frame is None or not {"element", "id"} <= set(frame):
            continue
        index = pd.MultiIndex.from_frame(frame[["element", "id"]])
        for i, name in enumerate(("parking", "lit", "height", "building:levels", "leisure")):
            if name == "parking" and key == "building":
                continue
            if key == "pois" and i >= 2:
                continue
            values = {k: v[i] for k, v in attributes.items() if v[i]}
            if values and name not in frame:
                frame[name] = pd.Series(values).reindex(index).to_numpy()
    if doors:
        x, y, kind = zip(*doors.values())
        entries = gpd.GeoDataFrame(
            {"id": list(doors), "entrance": kind}, geometry=gpd.points_from_xy(x, y), crs=4326
        )
        entries = entries[entries.intersects(box(*bbox))]
        layers["pois"] = pd.concat([layers.get("pois"), entries], ignore_index=True)


def read_extract(path, bbox):
    """Use GDAL's OSM reader for local .osm.pbf or .osm regional extracts."""
    fields = sorted(COLUMNS - {"id", "geometry", "element"} | {"natural"})
    config = [
        "[general]",
        "closed_ways_are_polygons=building,landuse,natural,amenity,leisure,man_made",
        "attribute_name_laundering=no",
    ]
    for layer in ("points", "lines", "multipolygons"):
        config.extend(
            [f"[{layer}]", "osm_id=yes", "attributes=" + ",".join(fields), "other_tags=no"]
        )
    with NamedTemporaryFile("w", suffix=".ini") as file:
        file.write("\n".join(config) + "\n")
        file.flush()

        def read(name, where):
            options = dict(layer=name, bbox=bbox, where=where, CONFIG_FILE=file.name)
            try:
                frame = pyogrio.read_dataframe(path, **options)
            except pyogrio.errors.DataLayerError as error:
                # Some extracts have unsorted node IDs. Retry with GDAL's
                # general index, keeping the faster default for sorted files.
                if "Non increasing node id" not in str(error):
                    raise
                setting = "OSM_USE_CUSTOM_INDEXING"
                previous = pyogrio.get_gdal_config_option(setting)
                try:
                    pyogrio.set_gdal_config_options({setting: "NO"})
                    frame = pyogrio.read_dataframe(path, **options)
                finally:
                    pyogrio.set_gdal_config_options({setting: previous})
            if "osm_way_id" in frame:
                frame["osm_id"] = frame.osm_id.fillna(frame.osm_way_id)
            frame["id"] = pd.to_numeric(frame.osm_id)
            return frame

        venues = "amenity IN ('parking','cinema','nightclub','theatre','casino')"
        towers = "man_made IN ('tower','mast','chimney')"
        nodes = read(
            "points",
            "highway IN ('street_lamp','traffic_signals','stop') OR entrance IS NOT NULL OR "
            + towers
            + " OR "
            + venues,
        )
        roads = read("lines", "highway IS NOT NULL OR aeroway IN ('runway','taxiway')")
        areas = read(
            "multipolygons",
            "building IS NOT NULL OR landuse IS NOT NULL OR natural IN ('water','wood') OR leisure IN ('stadium','pitch') OR "
            + towers
            + " OR "
            + venues,
        )
    special = pd.concat(
        [
            nodes[nodes.man_made.notna()],
            roads[roads.aeroway.notna()],
            areas[areas.man_made.notna() | areas.leisure.notna()],
        ],
        ignore_index=True,
    )
    return {
        "special": special,
        "highway": pd.concat(
            [roads[roads.highway.notna()], nodes[nodes.highway.notna()]], ignore_index=True
        ),
        "building": areas[areas.building.notna()],
        "water": areas[areas.natural == "water"],
        "natural": areas[areas.natural == "wood"],
        "landuse": areas[areas.landuse.notna()],
        "pois": pd.concat(
            [areas[areas.amenity.notna()], nodes[nodes.entrance.notna() | nodes.amenity.notna()]],
            ignore_index=True,
        ),
    }


def load_view(
    workspace,
    location,
    region,
    center,
    span,
    aspect,
    osm_file=None,
    region_bounds=None,
    *,
    local_only=False,
    realism=False,
):
    """Return projected layers and west, south, east, north in metres."""
    base = Path(workspace) / "downloads" / "regions" / location
    area = base / "area.geojson"
    cache = Path(workspace) / "cache" / "night-simulation"
    boundary = gpd.read_file(area).to_crs(4326) if area.exists() else None
    polygon = boundary.geometry.union_all() if boundary is not None else None
    if region_bounds is None and polygon is not None:
        region_bounds = tuple(round(value, 6) for value in polygon.bounds)
    if span == "region":
        if center or region_bounds is None:
            raise ValueError("For --span-km region use a cached region and omit --center")
        west, south, east, north = region_bounds
        lon, lat = (west + east) / 2, (south + north) / 2
    elif center:
        lat, lon = map(float, center.split(","))
    elif boundary is not None and {"center_lon", "center_lat"} <= set(boundary):
        lat, lon = boundary.center_lat.iloc[0], boundary.center_lon.iloc[0]
    elif local_only:
        raise ValueError("No cached centre for this region. Supply --center LAT,LON.")
    else:
        import osmnx as ox

        ox.settings.cache_folder = cache
        lat, lon = ox.geocode(region)
    if not (-80 <= lat <= 84 and -180 <= lon <= 180):
        raise ValueError("Use a latitude between -80 and 84 and a longitude between -180 and 180.")
    if region_bounds:
        # Match the north-up latitude correction and 2% inset of generate-map.
        # Use the same projection for close-ups within this region.
        middle = (region_bounds[1] + region_bounds[3]) / 2
        crs = CRS.from_proj4(f"+proj=eqc +lat_ts={middle} +x_0=21000000 +y_0=11000000 +datum=WGS84")
    else:
        crs = gpd.GeoSeries(gpd.points_from_xy([lon], [lat]), crs=4326).estimate_utm_crs()
    project = Transformer.from_crs(4326, crs, always_xy=True)
    x, y = project.transform(lon, lat)
    if span == "region":
        left, bottom, right, top = project.transform_bounds(*region_bounds)
        dx = min(right - left, (top - bottom) * aspect) * 0.48
    else:
        dx = span * 500
    dy = dx / aspect
    bounds = (x - dx, y - dy, x + dx, y + dy)
    inverse = Transformer.from_crs(crs, 4326, always_xy=True)
    bbox = inverse.transform_bounds(x - dx - 300, y - dy - 300, x + dx + 300, y + dy + 300)
    folder = base / "layers"
    if osm_file:
        if not Path(osm_file).is_file():
            raise ValueError(f"OSM extract not found: {osm_file}")
        print(f"Reading local OSM extract {osm_file}")
        layers = read_extract(osm_file, bbox)
    elif (
        polygon is not None
        and polygon.covers(box(*inverse.transform_bounds(*bounds)))
        and (folder / "highway.gpkg").exists()
        and (folder / "building.gpkg").exists()
    ):
        print(f"Reading cached OSM layers in {folder}")
        layers = {}
        for key in LAYERS:
            path = folder / f"{key}.gpkg"
            if path.exists():
                fields = set(pyogrio.read_info(path)["fields"])
                layers[key] = pyogrio.read_dataframe(
                    path, columns=sorted(fields & COLUMNS), bbox=bbox, use_arrow=True
                )
        enrich(layers, cache, polygon, bbox)
    elif local_only:
        raise ValueError(
            "Night backgrounds need cached roads and buildings covering this view. "
            "Use a smaller span, select another workspace or supply --osm-file."
        )
    else:
        layers = download_layers(cache, box(*bbox))

    # Optional context is local only, even when the roads came from a PBF.
    if realism or local_only:
        for key in ("natural", "ocean") if realism else ("ocean",):
            path = folder / f"{key}.gpkg"
            if path.is_file():
                columns = (
                    ["natural"]
                    if key == "natural" and "natural" in pyogrio.read_info(path)["fields"]
                    else []
                )
                layers[key] = pyogrio.read_dataframe(
                    path, columns=columns, bbox=bbox, use_arrow=True
                )
    for key in dict.fromkeys([*LAYERS, *layers]):
        frame = layers.get(key, gpd.GeoDataFrame(geometry=[], crs=4326))
        frame = frame[frame.geometry.notna() & ~frame.geometry.is_empty].to_crs(crs)
        layers[key] = frame.explode(ignore_index=True)
    return layers, bounds


def download_layers(cache, polygon):
    import osmnx as ox

    ox.settings.cache_folder = cache
    ox.settings.use_cache = True
    layers = {}
    for name, tags in LAYERS.items():
        print(f"Loading {name} from OpenStreetMap", flush=True)
        try:
            frame = ox.features_from_polygon(polygon, tags).reset_index()
        except (RequestException, ox._errors.ResponseStatusCodeError) as error:
            if name == "special":
                print(f"Skipping optional lighting features: {error}")
                continue
            raise ValueError(f"OpenStreetMap request for {name} failed: {error}") from error
        except ox._errors.InsufficientResponseError as error:
            if "No matching features" not in str(error):
                raise
            continue
        layers[name] = frame.loc[:, frame.columns.isin(COLUMNS)]
    return layers
