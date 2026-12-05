import argparse
import json
import re
from pathlib import Path

from osgeo import gdal, ogr, osr

gdal.UseExceptions()
ogr.UseExceptions()
def spatial_ref(value):
    ref = osr.SpatialReference()
    ref.SetFromUserInput(value)
    ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return ref

def box(x, y, width, height):
    return ogr.CreateGeometryFromWkt(
        f"POLYGON (({x} {y}, {x+width} {y}, {x+width} {y+height}, {x} {y+height}, {x} {y}))"
    )

def projected(geometry, source, target):
    result = geometry.Clone()
    result.Transform(osr.CoordinateTransformation(source, target))
    return result

def path_for(root, value):
    if value.startswith("NEST App/"):
        return root / "App" / value[len("NEST App/"):]
    return root / value

def write_geojson(path, features):
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False), encoding="utf-8")

def vector_layers(manifest, root):
    for row in manifest["layers"].values():
        source = manifest["sources"].get(row["key"], {})
        uri = source.get("derived_uri") if source.get("derived_provider") == "ogr" else None
        if uri:
            location, _, layer = uri.partition("|layername=")
            yield row["name"], path_for(root, location), layer or None, row.get("subset", "")
        elif not source.get("derived_uri") and row["key"].startswith(("gis/", "nest app/")):
            location = source.get("original_path")
            if location:
                path = path_for(root, location)
            elif row["key"].startswith("nest app/"):
                target = row["key"].split("|", 1)[0]
                path = root / "App" / target[len("nest app/"):]
            else:
                continue
            if path.suffix.lower() in {".geojson", ".gpkg", ".shp"}:
                suffix = row["key"].partition("|layername=")[2]
                yield row["name"], path, suffix or None, row.get("subset", "")
    yield "Egypt — Roads (corrected network)", root / "CLEAN GIS DATA/egypt_road_network_corrected.gpkg", None, ""

def clip_vectors(manifest, root, cell, grid_crs, gps):
    records, inventory = [], []
    for name, path, layer_name, subset in vector_layers(manifest, root):
        status = {"name": name, "file": str(path), "type": "vector", "features": 0}
        inventory.append(status)
        try:
            dataset = gdal.OpenEx(str(path), gdal.OF_VECTOR | gdal.OF_READONLY)
            layer = dataset.GetLayerByName(layer_name) if layer_name else dataset.GetLayer(0)
            crs = layer.GetSpatialRef().Clone()
            crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            clip = projected(cell, grid_crs, crs)
            layer.SetSpatialFilter(clip)
            if subset and layer.SetAttributeFilter(subset):
                raise ValueError("Could not apply source subset")
            for feature in layer:
                geometry = feature.GetGeometryRef()
                if geometry is None or geometry.IsEmpty():
                    continue
                try:
                    overlap = clip.Intersection(geometry)
                except RuntimeError:
                    overlap = clip.Intersection(geometry.MakeValid())
                if overlap is None or overlap.IsEmpty():
                    continue
                props = feature.items()
                props["source_layer"] = name
                props["source_fid"] = feature.GetFID()
                records.append({"type": "Feature", "geometry": json.loads(projected(overlap, crs, gps).ExportToJson()), "properties": props})
                status["features"] += 1
            status["status"] = "exported"
        except (AttributeError, RuntimeError, ValueError) as error:
            status.update(status="unavailable", reason=str(error))
    return records, inventory

def clip_raster(paths, cell, grid_crs, destination, label):
    for path in paths:
        ds = gdal.Open(str(path))
        source = ds.GetSpatialRef()
        source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        bounds = projected(cell, grid_crs, source).GetEnvelope()
        xmin, xmax, ymin, ymax = bounds
        x0, dx, _, y0, _, dy = ds.GetGeoTransform()
        if not (x0 <= xmin < xmax <= x0 + dx * ds.RasterXSize and y0 + dy * ds.RasterYSize <= ymin < ymax <= y0):
            continue
        out = gdal.Translate(str(destination), ds, projWin=(xmin, ymax, xmax, ymin),
                             creationOptions=["COMPRESS=DEFLATE", "PREDICTOR=1", "TILED=NO"])
        values = out.GetRasterBand(1).ReadAsArray()
        nodata = out.GetRasterBand(1).GetNoDataValue()
        valid = int((values != nodata).sum()) if nodata is not None else int(values.size)
        if not valid:
            out = None
            continue
        info = {"type": "raster", "name": label, "status": "exported", "source": str(path),
                "file": "rasters/" + destination.name, "size": [out.RasterXSize, out.RasterYSize],
                "native_pixel_size": [dx, abs(dy)], "valid_cells": valid}
        out = None
        return info
    return {"type": "raster", "name": label, "status": "unavailable", "reason": "No tile covering the cell returned valid data"}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("plot_id")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--portable-root", type=Path, required=True)
    args = parser.parse_args()
    match = re.fullmatch(r"NEST-(-?\d+)-(-?\d+)", args.plot_id)
    if match is None:
        parser.error("Use a grid ID such as NEST--87-647.")
    x, y = (int(value) * 5000 for value in match.groups())
    app = args.portable_root / "App"
    clean = args.portable_root / "CLEAN GIS DATA"
    grid = json.loads((app / "web/egypt-grid.json").read_text(encoding="utf-8"))
    if [x, y] not in grid["cells"] or grid["size"] != 5000:
        parser.error(f"{args.plot_id} is outside the local 5 km NEST grid.")
    grid_crs, gps = spatial_ref(grid["crs"]), spatial_ref("EPSG:4326")
    cell = box(x, y, 5000, 5000)
    margin_m = 500
    data_extent = box(x - margin_m, y - margin_m, 5000 + 2 * margin_m, 5000 + 2 * margin_m)
    output = args.destination
    (output / "rasters").mkdir(exist_ok=True, parents=True)
    write_geojson(output / "boundary.geojson", [{"type": "Feature",
        "geometry": json.loads(projected(cell, grid_crs, gps).ExportToJson()), "properties": {"plot_id": args.plot_id}}])
    write_geojson(output / "data_extent.geojson", [{"type": "Feature",
        "geometry": json.loads(projected(data_extent, grid_crs, gps).ExportToJson()),
        "properties": {"plot_id": args.plot_id, "margin_m": margin_m, "meaning": "requested export extent; individual datasets may be incomplete"}}])
    manifest = json.loads((app / "data/gis-assets/manifest.json").read_text(encoding="utf-8"))
    records, inventory = clip_vectors(manifest, args.portable_root, data_extent, grid_crs, gps)
    if not records:
        parser.error("No vector features intersect this cell in the local GIS.")
    write_geojson(output / f"{args.plot_id}_all_layers.geojson", records)
    raster_jobs = [
        ([clean / "land_products/worldcover2021/egypt.vrt"], "WorldCover_2021_10m.tif", "ESA WorldCover 2021"),
        (sorted((clean / "New folder (2)").glob("EMC_BUILT_S_NRES_E2022*.tif")), "built_surface_2022_ghsl_10_m.tif", "GHSL built-up surface 2022 10 m"),
        ([clean / "land_products/copdem90/egypt.vrt"], "Copernicus_DSM_native.tif", "Copernicus DSM native local mosaic"),
    ]
    for paths, filename, label in raster_jobs:
        inventory.append(clip_raster(paths, data_extent, grid_crs, output / "rasters" / filename, label))
    for raster in (inventory[-3], inventory[-1]):
        if raster["status"] != "exported":
            parser.error(f"Required raster unavailable: {raster['name']}")
    (output / "dataset-inventory.json").write_text(json.dumps({"plot_id": args.plot_id, "margin_m": margin_m, "data_extent": "data_extent.geojson", "datasets": inventory}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{args.plot_id}: {len(records)} vector features; {sum(bool(r.get('features')) for r in inventory)} intersecting vector layers.")
    for row in inventory:
        if row["status"] == "unavailable" or row["type"] == "raster":
            print(row)

if __name__ == "__main__":
    main()
