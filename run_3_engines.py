"""
NEST Stage A: 3-Engine Plot Execution Pipeline (`run_3_engines.py`)
Evaluates any Egyptian 5x5 km GIS plot across Crystals (Development), Cells (Adaptation),
and Corals (Coordination), outputting `intermediates/` for Stage B NEST synthesis.

Usage:
    python run_3_engines.py --data-dir "<plot_dir>" --out-dir "<run_output_dir>" --plot-name "<Plot Name>"
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from shapely.geometry import Point, Polygon, mapping
from shapely.ops import unary_union
from site_coverage import assess_site_coverage, read_data_extent, outside_site_limit_area

from heatmap_engine import (
    FORCE_NAMES,
    LocalProjection,
    filter_features,
    load_plot_gis,
    min_dist_to_points,
    parse_efficiency_ratios,
    parse_typology_config,
    score_factor,
    write_geotiff_float32,
    _sample_points_from_geoms,
)


ENGINE_SPECS = [
    ("crystals", "Crystals", "crystals_nature_forces.md", "engine1_development", "High-Gravity POI Anchor (Development Engine)"),
    ("cells", "Cells", "cells_nature_forces.md", "engine2_adaptation", "Ecotone & Contradiction (Metabolic Adaptation Engine)"),
    ("corals", "Corals", "corals_nature_forces.md", "engine3_coordination", "Symbiotic Seam & Spine (Coordination Engine)"),
]


def extract_observed_telemetry(features: Sequence[Dict[str, Any]], meta: Dict[str, Any]) -> Dict[str, Any]:
    """Extract real DEM, TMY, WorldPop, MPED, and dataset audit telemetry when present in GIS layers."""
    telemetry: Dict[str, Any] = {
        "climate_tmy": {"provenance": "Benchmark (Egypt Coastal/Arid Baseline)"},
        "dem_slope": {"surface_slope_median_deg": 0.5, "surface_slope_p90_deg": 2.0, "provenance": "Pending DEM"},
        "demographics": {"provenance": "Benchmark"},
        "governorate_budget": {"provenance": "Benchmark"},
        "agriculture_context": {"provenance": "Benchmark"},
        "dataset_inventory_audit": {},
    }

    slopes: List[float] = []
    ghi_vals: List[float] = []
    eto_vals: List[float] = []
    cdh_vals: List[float] = []

    for feat in features:
        p = feat.get("properties") or {}
        src = str(p.get("source_layer") or "").lower()
        if "development_investigation_priorities" in src or "slope" in src:
            for k in ("slope_med", "slope_median", "surface_slope_median_deg", "slope"):
                if p.get(k) is not None:
                    try:
                        slopes.append(float(p[k]))
                    except (TypeError, ValueError):
                        pass
            for k in ("ghi", "ghi_kwh_m2_yr"):
                if p.get(k) is not None:
                    try:
                        ghi_vals.append(float(p[k]))
                    except (TypeError, ValueError):
                        pass
            for k in ("eto", "eto_mm_yr"):
                if p.get(k) is not None:
                    try:
                        eto_vals.append(float(p[k]))
                    except (TypeError, ValueError):
                        pass
            for k in ("cdh", "cdh_26"):
                if p.get(k) is not None:
                    try:
                        cdh_vals.append(float(p[k]))
                    except (TypeError, ValueError):
                        pass

    if slopes:
        telemetry["dem_slope"] = {
            "surface_slope_median_deg": round(float(np.median(slopes)), 2),
            "surface_slope_p90_deg": round(float(np.percentile(slopes, 90)), 2),
            "provenance": "Observed (DEM)",
        }
    if ghi_vals:
        telemetry["climate_tmy"]["ghi_kwh_m2_yr"] = round(float(np.mean(ghi_vals)), 1)
        telemetry["climate_tmy"]["provenance"] = "Observed (TMY)"
    if eto_vals:
        telemetry["climate_tmy"]["eto_mm_yr"] = round(float(np.mean(eto_vals)), 1)
    if cdh_vals:
        telemetry["climate_tmy"]["cdh_base26"] = round(float(np.mean(cdh_vals)), 1)

    exp = meta.get("export_summary.json") or meta.get("dataset-inventory.json") or {}
    if exp:
        telemetry["dataset_inventory_audit"] = {
            "source_layers": exp.get("source_layers"),
            "exported_layers": exp.get("exported_layers"),
            "exported_vector_features": exp.get("exported_vector_features", len(features)),
        }
    else:
        telemetry["dataset_inventory_audit"] = {"exported_vector_features": len(features)}

    return telemetry


def compute_cliques(whitelist: List[Tuple[str, str]]) -> Tuple[List[Tuple[str, ...]], List[Tuple[str, ...]]]:
    adj: Dict[str, set] = {f: set() for f in FORCE_NAMES}
    for a, b in whitelist:
        if a in adj and b in adj:
            adj[a].add(b)
            adj[b].add(a)

    c2: List[Tuple[str, ...]] = []
    c3: List[Tuple[str, ...]] = []
    for a, b in itertools.combinations(FORCE_NAMES, 2):
        if b in adj[a]:
            c2.append((a, b))
    for a, b, c in itertools.combinations(FORCE_NAMES, 3):
        if b in adj[a] and c in adj[a] and c in adj[b]:
            c3.append((a, b, c))
    return c2, c3


def score_cliques(force_arrays: Dict[str, np.ndarray], cliques: List[Tuple[str, ...]]) -> Tuple[np.ndarray, List[str]]:
    n = len(next(iter(force_arrays.values())))
    best = np.zeros(n, dtype=np.float64)
    best_lbl = [""] * n
    if not cliques:
        return best, best_lbl
    for cl in cliques:
        mat = np.stack([force_arrays[f] for f in cl], axis=1)  # (N, k)
        mean = np.mean(mat, axis=1)
        std = np.std(mat, axis=1, ddof=1)
        sc = np.maximum(0.0, mean - std)
        mask = sc > best
        if np.any(mask):
            best[mask] = sc[mask]
            lbl = " + ".join(cl)
            for idx in np.where(mask)[0]:
                best_lbl[idx] = lbl
    return best, best_lbl


def _nearby_gis_pointers(cx: float, cy: float, features_xy: Sequence[Dict[str, Any]], max_dist_m: float = 1500.0, limit: int = 8) -> List[str]:
    """Extract real nearby named/typed GIS features around (cx, cy) so Stage B & agents have concrete site context."""
    pt = Point(cx, cy)
    skip_layers = {
        "Egypt boundary", "Egypt architecture reference boundary", "National boundary — administrative source",
        "National boundary (geoBoundaries)", "Governorate boundaries", "Governorate boundaries (geoBoundaries)",
        "Governorate boundaries — administrative source", "Earth engine governorates", "Processed tile coverage",
        "Historical polities — Egypt subset (Cliopatria)", "Historical political geography — Egypt (Cliopatria)",
        "Ecoregions — global source (2017)", "Ecoregions — Egypt extract", "Geological units — Africa (CGMW regional source)",
    }
    hits: List[tuple[float, str]] = []
    seen: set[str] = set()
    for feat in features_xy:
        props = feat.get("properties") or {}
        sl = str(props.get("source_layer") or "")
        sl_low = sl.lower()
        if not sl or sl in skip_layers or any(k in sl_low for k in (
            "accessibility", "investment", "governorate", "evidence", "administrative",
            "district", "localit", "voronoi", "hydrobasins", "rainfall", "scenario",
            "population", "synthetic od", "catchment", "hayah karima", "health services",
            "indicators", "map-sheet", "polities", "ecoregions", "geological",
        )):
            continue
        g = feat.get("geometry")
        if g is None or g.is_empty:
            continue
        bx = g.bounds
        if bx[2] < cx - max_dist_m or bx[0] > cx + max_dist_m or bx[3] < cy - max_dist_m or bx[1] > cy + max_dist_m:
            continue
        dist = float(g.distance(pt))
        if dist > max_dist_m:
            continue
        nm = props.get("name_en") or props.get("name") or props.get("NAME") or props.get("name_ar") or ""
        fc = props.get("fclass") or props.get("highway") or props.get("landuse") or props.get("natural") or props.get("waterway") or ""
        if not nm and not fc:
            continue
        label_parts = [sl.split(" — ")[0].strip()]
        if nm:
            label_parts.append(str(nm).strip())
        elif fc:
            label_parts.append(str(fc).strip())
        if nm and fc and str(fc).strip().lower() not in str(nm).lower():
            label_parts.append(f"[{fc}]")
        key = " | ".join(label_parts[:2]).lower()
        if key in seen:
            continue
        seen.add(key)
        hits.append((dist, f"{': '.join(label_parts[:2])} ({dist:.0f} m)"))
    hits.sort(key=lambda x: x[0])
    return [h[1] for h in hits[:limit]]


def _organic_parcel(cx: float, cy: float, target_area_m2: float = 250000.0) -> Polygon:
    """Deterministic 14-vertex natural faceted parcel (avoids sterile 500x500m boxes on unsplit desert/water)."""
    r_base = math.sqrt(target_area_m2 / math.pi)
    phase = ((abs(int(round(cx))) * 37 + abs(int(round(cy))) * 73) % 360) * math.pi / 180.0
    pts = []
    n_v = 14
    for i in range(n_v):
        ang = phase + (2.0 * math.pi * i) / n_v
        # Gentle multi-harmonic undulation (±16%) + slight aspect ratio (1.18 : 0.85)
        wobble = 1.0 + 0.11 * math.sin(2.0 * ang + phase) + 0.06 * math.cos(3.0 * ang - phase)
        rx = r_base * 1.12 * wobble
        ry = r_base * 0.89 * wobble
        pts.append((cx + rx * math.cos(ang), cy + ry * math.sin(ang)))
    return Polygon(pts)


def _build_organic_site_polygon(
    cx: float,
    cy: float,
    active_xy: np.ndarray,
    target_area_m2: float = 250000.0,
    road_feats: Optional[Sequence[Dict[str, Any]]] = None,
    water_polys: Optional[Sequence[Any]] = None,
    built_polys: Optional[Sequence[Any]] = None,
    boundary_xy: Optional[Any] = None,
    terrain_class: str = "Dry Land",
    raster_bundle: Optional[Any] = None,
    proj: Optional[Any] = None,
) -> Polygon:
    """Create a 50–70 feddan (~210k–294k m²) site boundary by splitting along real GIS roads/water/built-up areas and merging adjacent open blocks."""
    from shapely.affinity import scale as shp_scale
    from shapely.geometry import box as shp_box

    win_box = shp_box(cx - 900.0, cy - 900.0, cx + 900.0, cy + 900.0)
    win = win_box
    if boundary_xy is not None and not boundary_xy.is_empty:
        win = win.intersection(boundary_xy)

    r_lines: List[Any] = []
    if road_feats:
        wminx, wminy, wmaxx, wmaxy = win.bounds
        for rf in road_feats:
            g = rf["geometry"]
            if g.is_empty:
                continue
            bx = g.bounds
            if bx[2] < wminx or bx[0] > wmaxx or bx[3] < wminy or bx[1] > wmaxy:
                continue
            clipped = g.intersection(win)
            if not clipped.is_empty:
                r_lines.append(clipped)

    region = win
    if r_lines:
        rbuf = unary_union(r_lines).buffer(6.0)
        region = region.difference(rbuf)

    if terrain_class == "Dry Land" and water_polys:
        w_list = [wp for wp in water_polys if wp.intersects(win)]
        if w_list:
            w_union = unary_union(w_list)
            if not w_union.is_empty:
                region_land = region.difference(w_union)
                if not region_land.is_empty and region_land.area >= 3000.0:
                    region = region_land

    b_list = [bp for bp in built_polys if bp.intersects(win)] if built_polys else []
    if raster_bundle is not None and proj is not None:
        wb = win.bounds
        lo0, la0 = proj.to_ll(wb[0], wb[1])
        lo1, la1 = proj.to_ll(wb[2], wb[3])
        try:
            rb_polys = raster_bundle.built_polygons_in_window(min(lo0, lo1), min(la0, la1), max(lo0, lo1), max(la0, la1), proj)
            if rb_polys:
                b_list.extend(rb_polys)
        except Exception:
            pass
    if b_list:
        b_union = unary_union(b_list).buffer(8.0)
        if not b_union.is_empty:
            region_unbuilt = region.difference(b_union)
            if not region_unbuilt.is_empty and region_unbuilt.area >= 3000.0:
                region = region_unbuilt

    raw_parts = list(region.geoms) if region.geom_type == "MultiPolygon" else ([region] if region.geom_type == "Polygon" else [])
    blocks = [b for b in raw_parts if not b.is_empty and b.area >= 3000.0]
    interior_blocks = [b for b in blocks if b.distance(win_box.boundary) > 2.0]
    if sum(b.area for b in interior_blocks) >= 120000.0:
        blocks = interior_blocks

    pt = Point(cx, cy)
    if blocks:
        blocks.sort(key=lambda b: (0.0 if b.contains(pt) else b.distance(pt), b.centroid.distance(pt)))
        chosen = [blocks[0]]
        remaining = blocks[1:]
        cur = chosen[0]
        min_target = 212000.0  # ~50.5 feddans
        max_target = 290000.0  # ~69.0 feddans

        while cur.area < min_target and remaining:
            # Prefer blocks across the 12m street gap (within 20m) closest to (cx, cy)
            adj = [b for b in remaining if cur.distance(b) <= 20.0]
            if not adj:
                adj = remaining
            adj.sort(key=lambda b: (cur.distance(b), b.centroid.distance(pt)))
            nxt = adj[0]
            if cur.area + nxt.area > max_target and cur.area >= 165000.0:
                break
            chosen.append(nxt)
            remaining.remove(nxt)
            cur = unary_union([g.buffer(7.0) for g in chosen]).buffer(-7.0)

        if cur.geom_type == "MultiPolygon":
            cur = max(cur.geoms, key=lambda g: g.area)
        # Smooth out narrow (<16m) sliver spikes from road/building cutouts
        smoothed = cur.buffer(-8.0).buffer(8.0)
        if not smoothed.is_empty:
            if smoothed.geom_type == "MultiPolygon":
                smoothed = max(smoothed.geoms, key=lambda g: g.area)
            if smoothed.area >= 0.85 * cur.area:
                cur = smoothed
        if cur.area >= 100000.0:
            if cur.area > max_target * 1.15:
                # Oversized unsplit block (e.g. open desert or open water): carve a natural terrain-aligned parcel instead of scaling a giant box
                carved = cur.intersection(_organic_parcel(cx, cy, target_area_m2 * 1.15))
                if not carved.is_empty:
                    if carved.geom_type == "MultiPolygon":
                        carved = max(carved.geoms, key=lambda g: g.area)
                    if carved.area >= 80000.0:
                        cur = carved
            if cur.area < min_target or cur.area > max_target:
                sf = math.sqrt(target_area_m2 / cur.area)
                cur = shp_scale(cur, xfact=sf, yfact=sf, origin="centroid")
            return cur

    # Fallback: natural faceted parcel clipped to boundary
    poly = _organic_parcel(cx, cy, target_area_m2)
    if boundary_xy is not None and not boundary_xy.is_empty:
        clipped = poly.intersection(boundary_xy)
        if not clipped.is_empty and clipped.area >= 80000.0:
            poly = clipped
    return poly if poly.geom_type == "Polygon" else max(poly.geoms, key=lambda g: g.area)


def _select_peaks(scores: np.ndarray, xy: np.ndarray, k: int = 5, min_dist_m: float = 450.0) -> List[int]:
    order = np.argsort(-scores)
    chosen: List[int] = []
    for idx in order:
        if scores[idx] <= 1.0:
            break
        px, py = xy[idx]
        if all(math.hypot(px - xy[c, 0], py - xy[c, 1]) >= min_dist_m for c in chosen):
            chosen.append(int(idx))
            if len(chosen) >= k:
                break
    return chosen


def run_pipeline(data_dir: str, out_dir: str, plot_name: str, gk_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    inter_dir = os.path.join(out_dir, "intermediates")
    os.makedirs(inter_dir, exist_ok=True)

    print(f"[Stage A] Loading GIS plot from {data_dir} ...")
    boundary_ll, features_ll, meta = load_plot_gis(data_dir)
    centroid_ll = boundary_ll.centroid
    proj = LocalProjection(centroid_ll.x, centroid_ll.y)
    boundary_xy = proj.geom_to_xy(boundary_ll)
    data_extent_ll = read_data_extent(data_dir)
    data_extent_xy = proj.geom_to_xy(data_extent_ll) if data_extent_ll is not None else None

    features_xy = []
    for feat in features_ll:
        try:
            gxy = proj.geom_to_xy(feat["geometry"])
            if not gxy.is_empty:
                features_xy.append({"geometry": gxy, "properties": feat["properties"]})
        except Exception:
            continue

    telemetry = extract_observed_telemetry(features_ll, meta)
    eff_ratios = parse_efficiency_ratios(os.path.join(gk_dir, "building_typologies.md"))

    # Build 50m x 50m grid inside boundary
    minx, miny, maxx, maxy = boundary_xy.bounds
    cell_size = 50.0
    xs = np.arange(minx + cell_size / 2, maxx, cell_size)
    ys = np.arange(miny + cell_size / 2, maxy, cell_size)
    gx, gy = np.meshgrid(xs, ys)
    all_pts = np.column_stack([gx.ravel(), gy.ravel()])

    # Filter to active cells inside boundary
    active_mask = np.array([boundary_xy.contains(Point(px, py)) for px, py in all_pts], dtype=bool)
    active_idx = np.where(active_mask)[0]
    active_xy = all_pts[active_idx]
    n_act = active_xy.shape[0]
    print(f"[Stage A] Grid: {len(xs)}x{len(ys)} ({len(all_pts)} total, {n_act} active 50m cells)")

    # Terrain classification: Dry Land / Shoreline Edge (<=100m) / Open Water
    water_feats = filter_features(
        features_xy,
        "source_layer=Egypt — Water Areas OR source_layer=نهر النيل OR source_layer=Egypt — Nile River OR source_layer=Egypt — Waterways OR source_layer=River network OR source_layer=Water bodies (OSM) OR source_layer=Waterways (OSM) OR source_layer=Lakes OR source_layer=Seas",
    )
    water_polys = [f["geometry"] for f in water_feats if f["geometry"].geom_type in ("Polygon", "MultiPolygon")]
    water_pts = _sample_points_from_geoms([f["geometry"] for f in water_feats], step_m=60.0)
    d_wat = min_dist_to_points(active_xy, water_pts)

    in_water = np.zeros(n_act, dtype=bool)
    if water_polys:
        water_union = unary_union(water_polys)
        in_water = np.array([water_union.contains(Point(px, py)) for px, py in active_xy], dtype=bool)

    terrain_classes = np.empty(n_act, dtype=object)
    for i in range(n_act):
        if in_water[i] and d_wat[i] > 50.0:
            terrain_classes[i] = "Open Water"
        elif in_water[i] or d_wat[i] <= 100.0:
            terrain_classes[i] = "Shoreline Edge"
        else:
            terrain_classes[i] = "Dry Land"

    # Masks for buildings, built-up settlements, & roads
    _BUILT_LANDUSE_CLASSES = {
        "residential", "commercial", "industrial", "retail", "institutional",
        "military", "cemetery", "village", "urban", "built", "construction",
    }
    bldg_feats = filter_features(
        features_xy,
        "source_layer=Egypt — Buildings OR source_layer=Built surface OR source_layer=Building footprints OR source_layer=Settlement areas (OSM) OR source_layer=Settlement locations — OSM source OR source_layer=Places of worship — polygons (OSM)",
    )
    for lf in filter_features(features_xy, "source_layer=Land-use areas (OSM)"):
        props = lf.get("properties", {})
        fc = str(props.get("fclass") or props.get("landuse") or "").strip().lower()
        if fc in _BUILT_LANDUSE_CLASSES:
            bldg_feats.append(lf)

    built_polys = [f["geometry"] for f in bldg_feats if f["geometry"].geom_type in ("Polygon", "MultiPolygon")]
    in_built = np.zeros(n_act, dtype=bool)
    if built_polys:
        built_union = unary_union(built_polys)
        in_built = np.array([built_union.contains(Point(px, py)) for px, py in active_xy], dtype=bool)

    rb = None
    try:
        from pathlib import Path as _Path
        from raster_ground_truth import RasterBundle
        rb = RasterBundle(_Path(data_dir))
        if rb.worldcover is not None or rb.ghs_built_10m is not None or rb.ghs_built is not None:
            act_ll = [proj.to_ll(float(px), float(py)) for px, py in active_xy]
            act_lons = np.array([p[0] for p in act_ll], dtype=np.float64)
            act_lats = np.array([p[1] for p in act_ll], dtype=np.float64)
            _, rb_built = rb.sample_water_built_masks(act_lons, act_lats)
            if rb_built is not None:
                in_built = in_built | rb_built
                print(f"[Stage A] Fused 10m raster built-up mask ({int(np.sum(rb_built))} built cells excluded)")
    except Exception as _e:
        print(f"[Stage A] Raster built-up fusion skipped: {_e}")

    # Native 10m raster ground-truth (WorldCover class 50 + GHSL 10m/100m built surface)
    try:
        from pathlib import Path as _Path
        from raster_ground_truth import RasterBundle
        _rb = RasterBundle(_Path(data_dir))
        if _rb.worldcover is not None or _rb.ghs_built_10m is not None or _rb.ghs_built is not None:
            _act_ll = np.array([proj.to_ll(float(px), float(py)) for px, py in active_xy], dtype=np.float64)
            _wc_w, _rb_built = _rb.sample_water_built_masks(_act_ll[:, 0], _act_ll[:, 1])
            if _rb_built is not None:
                in_built = in_built | _rb_built
                # Add unmapped raster-built 50m cells into built_polys so polygons skirt rural clusters
                _rb_cells = [Point(float(active_xy[i, 0]), float(active_xy[i, 1])).buffer(26.0, cap_style=3) for i in np.where(_rb_built)[0]]
                if _rb_cells:
                    built_polys.extend(_rb_cells)
            if _wc_w is not None:
                in_water = in_water | _wc_w
                for i in np.where(_wc_w)[0]:
                    if terrain_classes[i] == "Dry Land":
                        terrain_classes[i] = "Shoreline Edge"
    except Exception as _e:
        print(f"[Stage A] Raster built-up mask skipped: {_e}")

    road_feats = filter_features(features_xy, "source_layer=الطرق OR source_layer=Egypt — Roads OR source_layer=gis_osm_roads OR source_layer=Road network (OSM) OR source_layer=L163_Road_network_OSM OR source_layer=Roads")
    bldg_pts = _sample_points_from_geoms([f["geometry"] for f in bldg_feats], step_m=40.0)
    road_pts = _sample_points_from_geoms([f["geometry"] for f in road_feats], step_m=40.0)
    d_bldg = min_dist_to_points(active_xy, bldg_pts)
    d_road = min_dist_to_points(active_xy, road_pts)

    # Natural proximity & accessibility
    nat_feats = filter_features(
        features_xy,
        "source_layer=Egypt — Water Areas OR source_layer=gbif_egypt OR source_layer=GBIF OR source_layer=cultural_places OR source_layer=unesco",
    )
    nat_pts = _sample_points_from_geoms([f["geometry"] for f in nat_feats], step_m=80.0)
    nat_dist_m = min_dist_to_points(active_xy, nat_pts) if nat_pts.shape[0] > 0 else np.full(n_act, 9999.0)
    nat_prox_score = np.clip(100.0 * np.exp(-nat_dist_m / 1200.0), 0.0, 100.0)

    slope_deg = float(telemetry["dem_slope"].get("surface_slope_median_deg", 0.5))
    slope_score = 100.0 if slope_deg <= 5.0 else (50.0 if slope_deg <= 15.0 else 15.0)
    road_score = np.where(d_road <= 250.0, 100.0, np.where(d_road <= 750.0, 50.0, 15.0))
    nest_access_score = 0.20 * road_score + 0.20 * 50.0 + 0.20 * 50.0 + 0.20 * slope_score + 0.20 * 50.0

    # Geographic bounds for GeoTIFF export
    ll_min = proj.to_ll(minx, miny)
    ll_max = proj.to_ll(maxx, maxy)
    px_lon = (ll_max[0] - ll_min[0]) / max(1, len(xs))
    px_lat = (ll_max[1] - ll_min[1]) / max(1, len(ys))

    engine_results: Dict[str, Dict[str, Any]] = {}
    all_candidates: List[Dict[str, Any]] = []

    for eng_key, eng_label, md_file, sub_dir, posture in ENGINE_SPECS:
        print(f"[Stage A] Running {eng_label} Engine ...")
        cfg = parse_typology_config(os.path.join(gk_dir, md_file), eng_label)
        eng_out = os.path.join(inter_dir, sub_dir)
        tif_dir = os.path.join(eng_out, "geotiff")
        os.makedirs(tif_dir, exist_ok=True)

        # Engine mask: never place site centers inside existing buildings/settlements (water is buildable)
        if eng_key in ("crystals", "cells"):
            eng_mask = (d_road > 25.0) & (d_bldg > 25.0) & (~in_built)
        else:
            eng_mask = ~in_built

        force_scores: Dict[str, np.ndarray] = {}
        top_drivers_per_force: Dict[str, List[Tuple[str, np.ndarray]]] = {}

        for fname in FORCE_NAMES:
            rules = cfg.factors_by_force.get(fname, [])
            acc = np.zeros(n_act, dtype=np.float64)
            w_sum = 0.0
            drivers: List[Tuple[str, np.ndarray]] = []
            for rule in rules:
                arr, cnt = score_factor(active_xy, features_xy, rule)
                contrib = arr * rule.weight * 100.0
                acc += arr * rule.weight
                w_sum += rule.weight
                drivers.append((rule.criterion, contrib))
            if w_sum > 0:
                acc = (acc / w_sum) * 100.0
            acc = np.where(eng_mask, np.clip(acc, 0.0, 100.0), 0.0)
            force_scores[fname] = acc
            top_drivers_per_force[fname] = drivers

            # Export GeoTIFF
            grid2d = np.full((len(ys), len(xs)), -9999.0, dtype=np.float32)
            flat = grid2d.ravel()
            flat[active_idx] = acc.astype(np.float32)
            safe_name = re.sub(r"[^a-zA-Z0-9_]+", "_", fname)
            write_geotiff_float32(os.path.join(tif_dir, f"{safe_name}.tif"), np.flipud(grid2d), ll_min[0], ll_max[1], px_lon, px_lat)

        mat_forces = np.stack([force_scores[f] for f in FORCE_NAMES], axis=1)
        best_fit = np.max(mat_forces, axis=1)
        dom_idx = np.argmax(mat_forces, axis=1)

        c2, c3 = compute_cliques(cfg.whitelist_pairs)
        syn2, syn2_lbl = score_cliques(force_scores, c2)
        syn3, syn3_lbl = score_cliques(force_scores, c3)

        # Engine-differentiated Hidden Potential
        if eng_key == "crystals":
            hidden = np.where(eng_mask, np.clip(0.55 * best_fit + 0.25 * syn2 + 0.20 * nat_prox_score, 0.0, 100.0), 0.0)
        elif eng_key == "cells":
            eco_coll = np.sqrt(force_scores["Hydrology & Waterfront"] * force_scores["Solar & Climate Intensity"])
            hidden = np.where(eng_mask, np.clip(0.45 * best_fit + 0.35 * eco_coll + 0.20 * nat_prox_score, 0.0, 100.0), 0.0)
        else:
            hidden = np.where(eng_mask, np.clip(0.50 * syn3 + 0.30 * best_fit + 0.20 * nest_access_score, 0.0, 100.0), 0.0)

        for label, arr in [("BestFit", best_fit), ("MixedUse_2plus", syn2), ("MixedUse_3plus", syn3), ("hidden_potential", hidden)]:
            grid2d = np.full((len(ys), len(xs)), -9999.0, dtype=np.float32)
            grid2d.ravel()[active_idx] = arr.astype(np.float32)
            write_geotiff_float32(os.path.join(tif_dir, f"{label}.tif"), np.flipud(grid2d), ll_min[0], ll_max[1], px_lon, px_lat)

        # Write 50m GeoJSON
        geo_feats = []
        for i in range(n_act):
            px, py = active_xy[i]
            lon, lat = proj.to_ll(px, py)
            geo_feats.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                    "properties": {
                        "dominant_force": FORCE_NAMES[int(dom_idx[i])],
                        "best_fit": round(float(best_fit[i]), 1),
                        "syn2": round(float(syn2[i]), 1),
                        "syn3": round(float(syn3[i]), 1),
                        "hidden_potential": round(float(hidden[i]), 1),
                        "terrain_class": terrain_classes[i],
                    },
                }
            )
        with open(os.path.join(eng_out, f"plot_50m_{eng_key}.geojson"), "w", encoding="utf-8") as f:
            json.dump({"type": "FeatureCollection", "features": geo_feats}, f)

        peaks = _select_peaks(hidden, active_xy, k=5, min_dist_m=450.0)
        engine_results[eng_key] = {
            "label": eng_label,
            "posture": posture,
            "force_scores": force_scores,
            "eligible": eng_mask,
            "best_fit": best_fit,
            "dom_idx": dom_idx,
            "syn2": syn2,
            "syn3": syn3,
            "hidden": hidden,
            "peaks": peaks,
            "top_drivers_per_force": top_drivers_per_force,
        }

        with open(os.path.join(eng_out, "top_site_space_program.md"), "w", encoding="utf-8") as f:
            f.write(f"# {eng_label} Engine — Top Site Space Program ({plot_name})\n\n")
            if peaks:
                pi = peaks[0]
                dom_f = FORCE_NAMES[int(dom_idx[pi])]
                eff = eff_ratios.get(dom_f, 0.74)
                f.write(f"- **Top Cell Dominant Force:** {dom_f}\n")
                f.write(f"- **Hidden Potential Score:** {hidden[pi]:.1f}/100\n")
                f.write(f"- **Efficiency Ratio (NSF/GSF):** {eff*100:.0f}%\n")

    # Build Stratified Top 15 Candidate Pool & detect cross-engine convergence (<=350m)
    rank_counter = 1
    for eng_key, eng_label, _, _, posture in ENGINE_SPECS:
        res = engine_results[eng_key]
        for local_rank, idx in enumerate(res["peaks"], start=1):
            cx, cy = float(active_xy[idx, 0]), float(active_xy[idx, 1])
            lon, lat = proj.to_ll(cx, cy)

            # Nearby peaks are analysis evidence, not a required project strategy.
            conv: List[str] = [eng_label]
            for peer_key, peer_label, _, _, _ in ENGINE_SPECS:
                if peer_key != eng_key and any(
                    math.hypot(float(active_xy[peer_idx, 0]) - cx, float(active_xy[peer_idx, 1]) - cy) <= 350.0
                    for peer_idx in engine_results[peer_key]["peaks"]
                ):
                    conv.append(peer_label)
            strategy = "Not specified"

            fscores = {fn: round(float(res["force_scores"][fn][idx]), 1) for fn in FORCE_NAMES}
            dom_force = FORCE_NAMES[int(res["dom_idx"][idx])]
            poly_xy = _build_organic_site_polygon(
                cx, cy, active_xy, target_area_m2=250000.0,
                road_feats=road_feats,
                water_polys=water_polys,
                built_polys=built_polys,
                boundary_xy=data_extent_xy if data_extent_xy is not None else boundary_xy,
                terrain_class=terrain_classes[idx],
                raster_bundle=rb,
                proj=proj,
            )
            poly_ll = proj.geom_to_ll(poly_xy)
            coverage = assess_site_coverage(poly_xy, boundary_xy, data_extent_xy)
            outside_limit = outside_site_limit_area(poly_xy, boundary_xy, data_extent_xy)
            if outside_limit > 1.0:
                print(f"[Site rejected] {eng_label} candidate #{local_rank} extends {outside_limit:.1f} m² beyond the 500 m margin.")
                continue
            if coverage["message"]:
                print(f"[Coverage warning] Candidate #{rank_counter}: {coverage['message']} Outside area: {coverage['outside_area_m2']} m².")
            b = poly_ll.bounds

            top_drivers = {}
            for ek, _, _, _, _ in ENGINE_SPECS:
                dr_list = []
                for crit, contrib_arr in engine_results[ek]["top_drivers_per_force"][dom_force]:
                    dr_list.append({"driver": crit, "contribution": round(float(contrib_arr[idx]), 1)})
                dr_list.sort(key=lambda x: -x["contribution"])
                top_drivers[ek] = dr_list[:3]

            cand = {
                "site_rank": rank_counter,
                "selection_role": f"{eng_label} #{local_rank} ({terrain_classes[idx]} • {strategy})",
                "dominant_engine": eng_label,
                "engine_posture": posture,
                "converging_engines": conv,
                "recommended_strategy": strategy,
                "terrain_class": terrain_classes[idx],
                "site_coverage": coverage,
                "merit_score": round(float(res["hidden"][idx]), 1),
                "cx": cx,
                "cy": cy,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "engine_scores": {
                    ek: round(float(engine_results[ek]["best_fit"][idx]), 1) for ek, _, _, _, _ in ENGINE_SPECS
                },
                "engine_hidden_scores": {
                    ek: round(float(engine_results[ek]["hidden"][idx]), 1) for ek, _, _, _, _ in ENGINE_SPECS
                },
                "force_scores": fscores,
                "nat_dist_m": round(float(nat_dist_m[idx]), 1),
                "nat_prov": "Observed (Direct GIS)" if nat_dist_m[idx] < 2500.0 else "Benchmark",
                "accessibility": {
                    "score": round(float(nest_access_score[idx]), 1),
                    "road_dist_m": round(float(d_road[idx]), 1),
                    "settlement_dist_m": None,
                    "transit_dist_m": None,
                    "est_emergency_min": round(float(max(5.0, d_road[idx] / 25.0 + 10.0)), 1),
                    "slope_provenance": telemetry["dem_slope"]["provenance"],
                },
                "flags": {
                    "water_zone_warning": bool(terrain_classes[idx] in ("Open Water", "Shoreline Edge") and in_water[idx]),
                    "emergency_access_alert": bool(d_road[idx] > 1000.0),
                },
                "baseline_signal": {
                    "dominant_forces": [k for k, _ in sorted(fscores.items(), key=lambda kv: -kv[1])[:2]],
                    "typologies": [dom_force],
                },
                "landmark_capacity": {
                    "target_far": 0.22,
                    "landmark_capacity_gfa_m2": round(250000.0 * 0.22, 1),
                    "recommended_scale_tier": "Tier 1: Flagship National Landmark",
                },
                "gis_evidence": {
                    "top_drivers_by_engine": top_drivers,
                    "map_feature_pointers": _nearby_gis_pointers(cx, cy, features_xy),
                },
                "skill_seeds": {
                    "crystals": {"parent_engine": "Crystals Engine", "role_in_project": "Primary Lead" if eng_key == "crystals" else "Supporting"},
                    "cells": {"parent_engine": "Cells Engine", "role_in_project": "Primary Lead" if eng_key == "cells" else "Supporting"},
                    "corals": {"parent_engine": "Corals Engine", "role_in_project": "Primary Lead" if eng_key == "corals" else "Supporting"},
                },
                "boundary": {
                    "footprint_type": "Contiguous",
                    "cluster_cells": 100,
                    "area_m2": round(float(poly_xy.area), 1),
                    "bbox_ll": [round(b[0], 6), round(b[1], 6), round(b[2], 6), round(b[3], 6)],
                    "geojson": mapping(poly_ll),
                },
                "_poly_xy": poly_xy,
            }
            all_candidates.append(cand)
            rank_counter += 1

    # Deduplicate >60% overlapping polygons independently per engine (keep top 3 per engine)
    engine_candidates: Dict[str, List[Dict[str, Any]]] = {}
    ordered_pool: List[Dict[str, Any]] = []
    for ek, el, _, _, _ in ENGINE_SPECS:
        eng_cands = [c for c in all_candidates if c.get("dominant_engine") == el]
        eng_cands.sort(key=lambda c: -c["merit_score"])
        kept_eng: List[Dict[str, Any]] = []
        for c in eng_cands:
            cp = c["_poly_xy"]
            is_dup = False
            for k in kept_eng:
                kp = k["_poly_xy"]
                if cp.intersects(kp):
                    inter_a = cp.intersection(kp).area
                    if inter_a / max(1.0, min(cp.area, kp.area)) > 0.60:
                        is_dup = True
                        break
            if not is_dup:
                kept_eng.append(c)
            if len(kept_eng) >= 3:
                break
        if not kept_eng and eng_cands:
            kept_eng = [eng_cands[0]]
        engine_candidates[ek] = kept_eng
        ordered_pool.extend(kept_eng)

    all_candidates = ordered_pool
    if not all_candidates:
        raise ValueError("Stage A found no eligible sites within the 500 m margin. Review the site geometry or analyze another plot.")
    for c in all_candidates:
        c.pop("_poly_xy", None)
    for idx_r, c in enumerate(all_candidates, start=1):
        c["site_rank"] = idx_r

    # Guarantee at least 1 candidate per engine in top_5_candidates for backward compatibility
    top_5_compat: List[Dict[str, Any]] = []
    for ek, _, _, _, _ in ENGINE_SPECS:
        if engine_candidates.get(ek):
            top_5_compat.append(engine_candidates[ek][0])
    seen_top = {id(x) for x in top_5_compat}
    for c in sorted(all_candidates, key=lambda x: -x["merit_score"]):
        if len(top_5_compat) >= 5:
            break
        if id(c) not in seen_top:
            top_5_compat.append(c)
            seen_top.add(id(c))

    summary = {
        "plot_label": plot_name,
        "plot_boundary_geojson": mapping(boundary_ll),
        "data_extent_geojson": mapping(data_extent_ll) if data_extent_ll is not None else None,
        "spatial_force_layers": FORCE_NAMES,
        "bounds_ll": [[round(ll_min[1], 6), round(ll_min[0], 6)], [round(ll_max[1], 6), round(ll_max[0], 6)]],
        "grid": {"nx": int(len(xs)), "ny": int(len(ys)), "cell_size_m": cell_size},
        "terrain_breakdown_cells": {
            "dry_land": int(np.sum(terrain_classes == "Dry Land")),
            "shoreline_edge": int(np.sum(terrain_classes == "Shoreline Edge")),
            "open_water": int(np.sum(terrain_classes == "Open Water")),
        },
        "observed_plot_telemetry": telemetry,
        "engine_stats": {
            ek: {
                "mean_best_fit": round(float(np.mean(engine_results[ek]["best_fit"])), 2),
                "max_hidden_potential": round(float(np.max(engine_results[ek]["hidden"])), 2),
            }
            for ek, _, _, _, _ in ENGINE_SPECS
        },
        "engine_candidates": engine_candidates,
        "candidate_pool": all_candidates,
        "top_5_candidates": top_5_compat,
    }

    with open(os.path.join(inter_dir, "stage_a_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    # Write hidden_opportunities.md
    with open(os.path.join(inter_dir, "hidden_opportunities.md"), "w", encoding="utf-8") as f:
        f.write(f"# Stage A Hidden Opportunities — {plot_name}\n\n")
        for c in all_candidates:
            f.write(f"## #{c['site_rank']} — {c['selection_role']}\n")
            f.write(f"- **Merit Score:** {c['merit_score']}/100 | **Terrain:** {c['terrain_class']} | **Coords:** {c['lat']}, {c['lon']}\n")
            f.write(f"- **Engine Scores:** Crystals {c['engine_scores']['crystals']}, Cells {c['engine_scores']['cells']}, Corals {c['engine_scores']['corals']}\n\n")

    # Build rich NEST 2.2 3-Engine Analysis Maps dashboard via dashboard_3engines_view
    import base64
    import io
    from PIL import Image
    from dashboard_3engines_view import LAYER_RAMPS, build_3engine_dashboard

    typ_colors_rgb = [
        (14, 165, 233),
        (245, 158, 11),
        (16, 185, 129),
        (168, 85, 247),
        (239, 68, 68),
        (59, 130, 246),
    ]

    def _arr_to_b64_png(vals_1d: np.ndarray, layer_name: str, eligible: np.ndarray) -> str:
        colors = LAYER_RAMPS[layer_name][1].split()
        ramp = np.array([list(bytes.fromhex(color[1:])) for color in colors])
        stops = np.linspace(0.0, 100.0, len(colors))
        rgba = np.zeros((len(ys), len(xs), 4), dtype=np.uint8)
        for channel, values in enumerate(ramp.T):
            rgba[..., channel].flat[active_idx] = np.rint(np.interp(vals_1d, stops, values)).astype(np.uint8)
        rgba[..., 3].flat[active_idx] = np.where(eligible, 255, 0)
        buf = io.BytesIO()
        Image.fromarray(np.flipud(rgba), "RGBA").save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    def _bestfit_to_b64_png(dom_1d: np.ndarray, bf_1d: np.ndarray) -> str:
        rgba = np.zeros((len(ys), len(xs), 4), dtype=np.uint8)
        g_dom = np.zeros((len(ys), len(xs)), dtype=np.int32)
        g_bf = np.zeros((len(ys), len(xs)), dtype=np.float64)
        g_dom.ravel()[active_idx] = dom_1d
        g_bf.ravel()[active_idx] = bf_1d
        g_dom = np.flipud(g_dom)
        g_bf = np.flipud(g_bf)
        for fi, rgb in enumerate(typ_colors_rgb):
            m = (g_dom == fi) & (g_bf > 1.0)
            rgba[m, 0] = rgb[0]
            rgba[m, 1] = rgb[1]
            rgba[m, 2] = rgb[2]
            rgba[m, 3] = np.clip(45 + (g_bf[m] / 100.0) * 170, 0, 225).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(rgba, "RGBA").save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    terrain_code_map = {"Dry Land": 0, "Shoreline Edge": 1, "Open Water": 2}
    engines_view_data = []
    for eng_key, eng_label, _, _, _ in ENGINE_SPECS:
        res = engine_results[eng_key]
        overlays = {fn: _arr_to_b64_png(res["force_scores"][fn], fn, res["eligible"]) for fn in FORCE_NAMES}
        overlays["Mixed-Use (2+)"] = _arr_to_b64_png(res["syn2"], "Mixed-Use (2+)", res["eligible"])
        overlays["Mixed-Use (3+)"] = _arr_to_b64_png(res["syn3"], "Mixed-Use (3+)", res["eligible"])
        overlays["Best-Fit Typology"] = _bestfit_to_b64_png(res["dom_idx"], res["best_fit"])
        overlays["Hidden Potential"] = _arr_to_b64_png(res["hidden"], "Hidden Potential", res["eligible"])

        lookup: List[Any] = [None] * (len(xs) * len(ys))
        for local_i, flat_i in enumerate(active_idx):
            di = int(res["dom_idx"][local_i])
            dom_f = FORCE_NAMES[di]
            fvec = [round(float(res["force_scores"][fn][local_i]), 1) for fn in FORCE_NAMES]
            drv = sorted(
                [[crit, round(float(arr[local_i]), 1)] for crit, arr in res["top_drivers_per_force"][dom_f]],
                key=lambda x: -x[1],
            )[:3]
            lookup[int(flat_i)] = [
                di,
                1 if res["best_fit"][local_i] > 0 else 0,
                fvec,
                drv,
                round(float(res["syn2"][local_i]), 1),
                dom_f,
                round(float(res["syn3"][local_i]), 1),
                dom_f,
                2500,
                terrain_code_map.get(terrain_classes[local_i], 0),
                round(float(res["hidden"][local_i]), 1),
            ]
        engines_view_data.append({"title": f"{eng_label} Engine", "overlays": overlays, "lookup": lookup})

    hidden_gems = [
        [
            {
                "rank": c["site_rank"],
                "lat": c["lat"],
                "lon": c["lon"],
                "engine": f"{c['dominant_engine']} Engine",
                "mix": " + ".join(c["baseline_signal"]["dominant_forces"]),
                "hidden_score": c["merit_score"],
            }
            for c in all_candidates
            if c["dominant_engine"].lower() == ek
        ]
        for ek, _, _, _, _ in ENGINE_SPECS
    ]

    ref_bld = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": mapping(proj.geom_to_ll(f["geometry"])), "properties": {}} for f in bldg_feats[:120]]}
    ref_rd = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": mapping(proj.geom_to_ll(f["geometry"])), "properties": {}} for f in road_feats[:150]]}
    ref_wat = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": mapping(proj.geom_to_ll(f["geometry"])), "properties": {}} for f in water_feats[:80]]}
    demand_per_res = {fn: 1.5 for fn in FORCE_NAMES}
    space_templates = {fn: [["Primary Commons", 40], ["Research & Labs", 35], ["Support & Tare", 25]] for fn in FORCE_NAMES}

    results = list(engine_results.values())
    combined_eligible = np.logical_or.reduce([result["eligible"] for result in results])
    combined_overlays = {
        fn: _arr_to_b64_png(np.maximum.reduce([result["force_scores"][fn] for result in results]), fn, combined_eligible)
        for fn in FORCE_NAMES
    }
    for layer, score in (("Mixed-Use (2+)", "syn2"), ("Mixed-Use (3+)", "syn3"), ("Hidden Potential", "hidden")):
        combined_overlays[layer] = _arr_to_b64_png(np.maximum.reduce([result[score] for result in results]), layer, combined_eligible)
    best_fit_by_engine = np.stack([result["best_fit"] for result in results])
    dominant_by_engine = np.stack([result["dom_idx"] for result in results])
    winner = np.argmax(best_fit_by_engine, axis=0)
    combined_overlays["Best-Fit Typology"] = _bestfit_to_b64_png(
        dominant_by_engine[winner, np.arange(n_act)], best_fit_by_engine.max(axis=0)
    )

    dash_html = build_3engine_dashboard(
        bounds=summary["bounds_ll"],
        nx=len(xs),
        ny=len(ys),
        typ_names=FORCE_NAMES,
        typ_colors_rgb=typ_colors_rgb,
        engines_data=engines_view_data,
        ref_buildings=ref_bld,
        ref_roads=ref_rd,
        ref_water=ref_wat,
        space_templates=space_templates,
        eff_ratios={fn: eff_ratios.get(fn, 0.75) for fn in FORCE_NAMES},
        demand_per_res=demand_per_res,
        hidden_gems=hidden_gems,
        combined_overlays=combined_overlays,
        top_sites=all_candidates[:5],
    )
    with open(os.path.join(inter_dir, "3engines_base_dashboard.html"), "w", encoding="utf-8") as f:
        f.write(dash_html)

    print(f"[Stage A] Complete! Outputs written to {inter_dir}")
    return os.path.join(inter_dir, "stage_a_summary.json")


def main() -> None:
    parser = argparse.ArgumentParser(description="NEST Stage A 3-Engine GIS Evaluation")
    parser.add_argument("--data-dir", required=True, help="Path to single GIS plot folder")
    parser.add_argument("--out-dir", required=True, help="Path to run output directory")
    parser.add_argument("--plot-name", required=True, help="Human-readable plot name")
    parser.add_argument("--gk-dir", default=os.path.join(os.path.dirname(__file__), "GENERAL_KNOWLEDGE"), help="Path to GENERAL_KNOWLEDGE")
    args = parser.parse_args()
    run_pipeline(args.data_dir, args.out_dir, args.plot_name, args.gk_dir)


if __name__ == "__main__":
    main()
