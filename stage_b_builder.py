#!/usr/bin/env python3
"""
NEST Stage B Hybrid Seed Expander (`stage_b_builder.py`)
========================================================
Takes compact, AI-authored architectural/programmatic seeds (`site_1_seed.json`..`site_5_seed.json`
or a single `seeds.json`) + `intermediates/stage_a_summary.json` and deterministically builds
a fully reconciled `stage_b_projects.json` with:
  - 50–70 feddan organic site boundaries snapped from Stage A candidates
  - Non-overlapping `L-01..L-0N` landscape zone polygons summing to 100.0%
  - Zero-encroachment `footprints[]` matching Tier 1 (18%–25%) / Precinct (28%–35%) targets
  - Exact GFA reconciliation across `built_gfa`, `spaces[]`, and `interior_zones[]`
  - Deterministic Whole-Site Financial KPIs (`fin` + `econ_evidence`)
  - Cross-portfolio diversity audit (idioms, registers, titles)

Usage:
  python stage_b_builder.py --run-dir outputs_nest_12_683 --seeds-dir outputs_nest_12_683/intermediates/seeds
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
from shapely.affinity import rotate as shp_rotate, scale as shp_scale, translate as shp_translate
from shapely.geometry import Point, Polygon, box, mapping, shape
from shapely.ops import unary_union

from heatmap_engine import LocalProjection
from financial_display import REQUIRED_FINANCIAL_EVIDENCE
from site_coverage import assess_site_coverage, read_plot_boundary, read_data_extent, outside_site_limit_area

FEDDAN_M2 = 4200.833

ZONE_COLORS = {
    "preserve": "#15803d",
    "restore": "#0d9488",
    "enhance": "#ca8a04",
    "activate": "#d97706",
}


def _ensure_poly(geom) -> Polygon:
    if geom is None or geom.is_empty:
        return Polygon()
    g = geom.buffer(0)
    if g.geom_type == "Polygon":
        return g
    if g.geom_type in ("MultiPolygon", "GeometryCollection"):
        polys = [p for p in g.geoms if p.geom_type == "Polygon" and not p.is_empty]
        return max(polys, key=lambda p: p.area) if polys else Polygon()
    return Polygon()


def _scale_site_to_feddans(site_m: Polygon, target_feddans: float) -> Polygon:
    target_feddans = max(50.0, min(70.0, float(target_feddans)))
    target_m2 = target_feddans * FEDDAN_M2
    cur_m2 = max(site_m.area, 1.0)
    if 50.0 * FEDDAN_M2 <= cur_m2 <= 70.0 * FEDDAN_M2:
        return site_m
    s = math.sqrt(target_m2 / cur_m2)
    c = site_m.centroid
    return _ensure_poly(shp_scale(site_m, xfact=s, yfact=s, origin=(c.x, c.y)))


def _slice_polygon_by_shares(site_m: Polygon, shares: list[float], bearing_deg: float = 0.0) -> list[Polygon]:
    """Slice `site_m` along `bearing_deg` into contiguous non-overlapping strips matching `shares`."""
    total = sum(max(s, 1.0) for s in shares)
    norm = [max(s, 1.0) / total for s in shares]
    c = site_m.centroid
    rot = shp_rotate(site_m, -bearing_deg, origin=(c.x, c.y))
    minx, miny, maxx, maxy = rot.bounds
    span_x = max(maxx - minx, 1.0)

    cuts = [minx]
    cum = 0.0
    for frac in norm[:-1]:
        cum += frac
        target_area = rot.area * cum
        lo, hi = minx, maxx
        for _ in range(28):
            mid = 0.5 * (lo + hi)
            left_piece = rot.intersection(box(minx - 10, miny - 10, mid, maxy + 10))
            if left_piece.area < target_area:
                lo = mid
            else:
                hi = mid
        cuts.append(0.5 * (lo + hi))
    cuts.append(maxx + 10.0)

    out: list[Polygon] = []
    for i in range(len(norm)):
        strip = box(cuts[i] - (10.0 if i == 0 else 0.0), miny - 10.0, cuts[i + 1], maxy + 10.0)
        piece_rot = rot.intersection(strip)
        piece = _ensure_poly(shp_rotate(piece_rot, bearing_deg, origin=(c.x, c.y)))
        if piece.is_empty:
            piece = site_m.buffer(-span_x * 0.45)
        out.append(piece)
    return out


def _make_archetype_footprint(cx: float, cy: float, area_m2: float, archetype: str, bearing_deg: float) -> Polygon:
    arch = (archetype or "bar").lower()
    side = math.sqrt(max(area_m2, 100.0))
    if arch in ("ring", "oculus_ring", "circular_ring"):
        r_out = side * 0.85
        r_in = side * 0.50
        raw = Point(0, 0).buffer(r_out, resolution=32).difference(Point(0, 0).buffer(r_in, resolution=32))
    elif arch in ("stepped_terrace", "amphitheater", "horseshoe"):
        r_out = side * 1.05
        r_in = side * 0.45
        ring = Point(0, 0).buffer(r_out, resolution=32).difference(Point(0, 0).buffer(r_in, resolution=32))
        raw = ring.intersection(box(-r_out * 1.1, 0.0, r_out * 1.1, r_out * 1.1))
    elif arch in ("fan", "spiral", "radial"):
        pts = [(0.0, 0.0)]
        r_base = side * 1.35
        for k in range(13):
            ang = math.radians(-55.0 + k * (110.0 / 12.0))
            r_k = r_base * (0.78 + 0.22 * (k / 12.0))
            pts.append((r_k * math.cos(ang), r_k * math.sin(ang)))
        raw = Polygon(pts).difference(Point(0, 0).buffer(side * 0.28, resolution=16))
    elif arch in ("spine", "bridge_span"):
        w, d = side * 2.9, max(12.0, side * 0.34)
        raw = unary_union([
            box(-w / 2, -d / 2, w / 2, d / 2),
            box(-w * 0.45, -d * 1.1, -w * 0.22, d * 1.1),
            box(w * 0.22, -d * 1.1, w * 0.45, d * 1.1),
        ])
    elif arch in ("crescent", "arc"):
        w, d = side * 1.85, side * 0.54
        raw = box(-w / 2, -d / 2, w / 2, d / 2).buffer(d * 0.25)
        notch = box(-w * 0.24, -d * 0.65, w * 0.24, -d * 0.05)
        raw = raw.difference(notch)
    elif arch in ("courtyard", "mat_courtyard"):
        w = side * 1.25
        raw = box(-w / 2, -w / 2, w / 2, w / 2).difference(box(-w * 0.22, -w * 0.22, w * 0.22, w * 0.22))
    elif arch in ("l_shape", "wing"):
        w = side * 1.4
        raw = unary_union([box(-w / 2, -w / 2, w / 2, -w * 0.05), box(-w / 2, -w / 2, -w * 0.05, w / 2)])
    elif arch in ("pier", "boardwalk"):
        w, d = side * 3.4, max(8.0, side * 0.29)
        raw = box(-w / 2, -d / 2, w / 2, d / 2)
    else:  # bar / cluster / default
        w, d = side * 1.75, side * 0.57
        raw = box(-w / 2, -d / 2, w / 2, d / 2).buffer(2.0)

    raw = _ensure_poly(raw)
    s = math.sqrt(max(area_m2, 50.0) / max(raw.area, 1.0))
    scaled = shp_scale(raw, xfact=s, yfact=s, origin=(0, 0))
    rotated = shp_rotate(scaled, bearing_deg, origin=(0, 0))
    return _ensure_poly(shp_translate(rotated, xoff=cx, yoff=cy))


def _is_tare_role(role: str) -> bool:
    r = str(role or "").lower()
    return any(k in r for k in ("tare", "circulation", "boh", "mep", "service", "core"))


def _load_commercial_screening_questions() -> list[str]:
    """Read commercial_screening_questions dynamically from GENERAL_KNOWLEDGE/NEST_Typologies_and_User_Scenarios.json."""
    p = Path(__file__).resolve().parent / "GENERAL_KNOWLEDGE" / "NEST_Typologies_and_User_Scenarios.json"
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return [str(q) for q in (data.get("commercial_screening_questions") or []) if str(q).strip()]
    except Exception:
        return []


def _reconcile_interior_zones(iz_list: list[dict], target_area: int) -> list[dict]:
    if not iz_list:
        return []
    raw_sum = sum(max(int(z.get("area_m2", 0)), 100) for z in iz_list)
    out = []
    running = 0
    for idx, z in enumerate(iz_list):
        z_copy = dict(z)
        if idx == len(iz_list) - 1:
            val = max(100, target_area - running)
        else:
            val = max(100, int(round(max(int(z.get("area_m2", 0)), 100) / raw_sum * target_area)))
            running += val
        z_copy["area_m2"] = val
        out.append(z_copy)
    return out


def _compute_financials(seed: dict, built_gfa_m2: float, site_m2: float) -> tuple[dict, dict]:
    f = seed.get("financials") or {}
    b_rate = float(f.get("building_capex_usd_per_m2", 1850.0))
    l_rate = float(f.get("landscape_capex_usd_per_m2", 75.0))
    b_capex_m = (built_gfa_m2 * b_rate) / 1e6
    l_capex_m = (site_m2 * l_rate) / 1e6
    tot_capex_m = b_capex_m + l_capex_m
    rev_m = float(f.get("annual_rev_m_usd", max(4.5, tot_capex_m * 0.24)))
    opex_ratio = float(f.get("opex_ratio", 0.34))
    ebitda_m = rev_m * (1.0 - opex_ratio)
    payback = tot_capex_m / ebitda_m if ebitda_m > 0 and tot_capex_m > 0 else None

    fin = {
        "capex": f"${tot_capex_m:.1f}M",
        "capex_split": f"Building ${b_capex_m:.1f}M + Landscape ${l_capex_m:.1f}M",
        "rev": f"${rev_m:.1f}M/yr",
        "irr": "Not calculated",
        "roi": "Not calculated",
        "payback": f"{payback:.1f} yrs (illustrative)" if payback is not None else "Not estimated",
        "feasibility_status": "Not yet established",
        "estimate_status": "Illustrative estimates; inputs and assumptions are unverified",
        "financial_method": "Simple payback uses estimated annual operating surplus before taxes, financing, replacement costs and changes over time. IRR and ROI require a supported cash-flow model.",
        "assumptions": {"building_capex_usd_per_m2": b_rate, "landscape_capex_usd_per_m2": l_rate,
                        "annual_revenue_usd_m": rev_m, "operating_cost_ratio": opex_ratio,
                        "defaulted_inputs": [key for key in ("building_capex_usd_per_m2", "landscape_capex_usd_per_m2", "annual_rev_m_usd", "opex_ratio") if key not in f]},
        "evidence_to_collect_or_verify": REQUIRED_FINANCIAL_EVIDENCE,
        "pilot": f.get("pilot", f"Phase 0 Arrival & Site Spine — ${max(1.8, tot_capex_m * 0.08):.1f}M"),
        "scenarios": "Not calculated; supported cash-flow scenarios are required.",
    }
    econ = {
        "revenue_mix": f.get("revenue_mix", [
            {"stream": "Core Program & Hospitality", "share_pct": 48, "annual_rev": f"${rev_m*0.48:.1f}M"},
            {"stream": "Research / Concessions & Leases", "share_pct": 32, "annual_rev": f"${rev_m*0.32:.1f}M"},
            {"stream": "Public Events & Landscape Activation", "share_pct": 20, "annual_rev": f"${rev_m*0.20:.1f}M"},
        ]),
        "funding_partners": f.get("funding_partners", ["TSFE Co-Investment", "Private Operator Concession", "Green Climate Facility"]),
    }
    return fin, econ


class SiteOutsideLimit(ValueError):
    """A candidate or resized project crosses the 500 m site limit."""


def build_project_from_seed(seed: dict, stage_a: dict, raster_bundle: Any = None) -> dict:
    rank = int(seed["rank"])
    cands = stage_a.get("candidate_pool") or []
    cand = next((c for c in cands if int(c.get("site_rank", -1)) == int(seed.get("candidate_rank", rank))), None)
    if cand is None and rank - 1 < len(cands):
        cand = cands[rank - 1]
    if cand is None:
        raise ValueError(f"Could not match candidate in stage_a_summary.json for seed rank #{rank}")

    raw_geo = cand["boundary"]["geojson"]
    site_ll_raw = _ensure_poly(shape(raw_geo))
    c_ll = site_ll_raw.centroid
    proj = LocalProjection(float(c_ll.x), float(c_ll.y))
    original_site_m = _ensure_poly(proj.geom_to_meters(site_ll_raw))
    plot_geometry = stage_a.get("plot_boundary_geojson")
    plot_m = proj.geom_to_meters(shape(plot_geometry)) if plot_geometry else None
    data_geometry = stage_a.get("data_extent_geojson")
    data_m = proj.geom_to_meters(shape(data_geometry)) if data_geometry else None
    outside = outside_site_limit_area(original_site_m, plot_m, data_m)
    if outside > 1.0:
        raise SiteOutsideLimit(f"Project #{rank}: candidate extends {outside:.1f} m² beyond the 500 m margin.")
    site_m = _scale_site_to_feddans(original_site_m, float(seed.get("target_feddans", 58.0)))
    outside = outside_site_limit_area(site_m, plot_m, data_m)
    if outside > 1.0:
        raise SiteOutsideLimit(f"Project #{rank}: resized site extends {outside:.1f} m² beyond the 500 m margin.")
    site_coverage = assess_site_coverage(site_m, plot_m, data_m)
    site_area_m2 = site_m.area
    site_feddans = site_area_m2 / FEDDAN_M2

    # 1. Volume Space Program (compute building ground footprint first for buildable-envelope check)
    vols_seed = seed.get("volumes") or []
    footprints: list[dict] = []
    volumes_out = []
    total_gfa_m2 = 0
    total_footprint_m2 = 0.0

    for vs in vols_seed:
        v_gfa = int(vs.get("area_m2", 12000))
        total_gfa_m2 += v_gfa
        floors = max(1, int(vs.get("floors", 2)))
        total_footprint_m2 += v_gfa / float(floors)
        iz_reconciled = _reconcile_interior_zones(vs.get("interior_zones") or [], v_gfa)
        tare_m2 = sum(int(z.get("area_m2", 0)) for z in iz_reconciled if _is_tare_role(z.get("role", "")))
        nsf_m2 = max(0, v_gfa - tare_m2)
        nsf_pct = round((nsf_m2 / max(1, v_gfa)) * 100.0, 1)
        volumes_out.append({
            "name": vs["name"],
            "use": vs.get("use", ""),
            "area_m2": f"{v_gfa:,} m²",
            "gsf_m2": v_gfa,
            "nsf_m2": nsf_m2,
            "tare_m2": tare_m2,
            "nsf_gsf_pct": nsf_pct,
            "height_floors": vs.get("height_floors", f"{floors} {'floor' if floors == 1 else 'floors'} · {floors * 4.5:.1f} m"),
            "shape_reason": vs.get("shape_reason", ""),
            "interior_zones": iz_reconciled,
        })

    # 2. GIS-Driven 5-Tier Organic Landscape Zones + Verified Buildable Envelope
    from landscape_zoning import build_gis_landscape_zones

    z_seeds = seed.get("landscape_zones") or []
    bearing = float(seed.get("site_bearing_deg", 15.0))
    landscape_zones, buildable_envelope = build_gis_landscape_zones(
        site_m=site_m,
        proj=proj,
        raster_bundle=raster_bundle,
        cand=cand,
        z_seeds=z_seeds,
        site_bearing_deg=bearing,
        built_footprint_m2=total_footprint_m2,
    )

    fin, econ = _compute_financials(seed, total_gfa_m2, site_area_m2)

    eng_raw = str(seed.get("engine") or cand.get("dominant_engine") or "Crystals").strip()
    eng_norm = "Crystals" if "crystal" in eng_raw.lower() else ("Cells" if "cell" in eng_raw.lower() else ("Corals" if "coral" in eng_raw.lower() else eng_raw.title()))

    return {
        "rank": rank,
        "engine": eng_norm,
        "engine_lenses": seed.get("engine_lenses") or [],
        "candidate_rank": cand.get("site_rank"),
        "site_coverage": site_coverage,
        "context_warnings": seed.get("context_warnings") or [],
        "site_force_scores": cand.get("force_scores") or {},
        "site_force_score_engine": cand.get("dominant_engine"),
        "title": seed["title"],
        "subtitle": seed["subtitle"],
        "nature_hero": seed.get("nature_hero") or "Sun, Wind & Coast",
        "strategy": seed.get("strategy", cand.get("recommended_strategy", "Select")),
        "tier": seed.get("tier", "Tier 1: Flagship National Landmark"),
        "idiom": seed["idiom"],
        "precedent": seed["precedent"],
        "concept_register": seed.get("concept_register", "Concrete & Tectonic"),
        "is_water": bool(seed.get("is_water", False)),
        "nat_prov": cand.get("nat_prov", "Observed GIS"),
        "lat": float(c_ll.y),
        "lon": float(c_ll.x),
        "footprint_type": cand["boundary"].get("footprint_type", "Contiguous"),
        "area_m2": round(site_area_m2),
        "area_feddans": round(site_feddans, 1),
        "cells": cand["boundary"].get("cluster_cells", []),
        "built_gfa": f"{total_gfa_m2:,} m²",
        "access": int((cand.get("accessibility") or {}).get("score", 75) if isinstance(cand.get("accessibility"), dict) else cand.get("accessibility", 75)),
        "scores": cand.get("engine_scores", {"crystals": 80, "cells": 75, "corals": 78}),
        "flags": cand.get("flags", []),
        "map_pointers": seed.get("map_pointers", cand.get("gis_evidence", {}).get("map_feature_pointers", [])[:5]),
        "thesis_summary": seed["thesis_summary"],
        "thesis_detailed": seed["thesis_detailed"],
        "engine_trace": seed["engine_trace"],
        "engine_reasoning": seed.get("engine_reasoning") or {},
        "nature_to_bldg": seed["nature_to_bldg"],
        "bldg_to_nature": seed["bldg_to_nature"],
        "experience_arc": seed.get("experience_arc") or {
            "core_idea": f"{seed['thesis_summary'].get('gesture_line', '')} — a distributed constellation celebrating the site's natural hero.",
            "visit_mode": "Day-to-Night · Eco-Stay",
            "atmosphere": f"{seed.get('orientation', '')} {seed.get('shape_logic', '')}".strip(),
            "journey": [
                {"moment": "Shaded Threshold Arrival", "detail": "Gradual transition from regional access into restored native landscape."},
                {"moment": "Core Nature Encounter", "detail": seed["thesis_summary"].get("hook", "")},
                {"moment": "Signature Experience Nodes & Trails", "detail": ", ".join(seed.get("activities", [])[:4])},
                {"moment": "Curated Dining & Eco-Stay", "detail": "Experience-curated local tasting kitchen, artisan outpost, and dusk-to-dawn eco-lodges."},
            ],
        },
        "visual_direction": seed.get("visual_direction") or {
            "architectural_language": seed["thesis_summary"].get("gesture_line", ""),
            "aerial_composition": f"Dispersed buildings and restored landscape trails filling the {seed.get('target_feddans', 58):.0f}-feddan site.",
            "hero_threshold_scene": seed["thesis_summary"].get("hook", ""),
            "lighting_mood": seed.get("experience_arc", {}).get("atmosphere", "Warm late-afternoon directional light with crisp shadow relief."),
            "materials_palette": "Regionally authentic stone, desert-aggregate concrete, weathered timber, and native arid planting.",
            "camera_cue": "",
        },
        "activities": seed.get("activities", []),
        "spaces": seed.get("spaces", []),
        "landscape_summary": seed.get("landscape_summary") or " · ".join(
            f"{z.get('code', f'L-0{i+1}')} {z.get('name', '')} ({z.get('share_pct', 25)}%)"
            for i, z in enumerate(landscape_zones)
        ),
        "landscape_zones": landscape_zones,
        "buildable_envelope": buildable_envelope,
        "landscape_landforms": seed.get("landscape_landforms", []),
        "landscape_elements": seed.get("landscape_elements", []),
        "fin": fin,
        "econ_evidence": econ,
        "commercial_screening": [
            {
                "question": q,
                "answer": (
                    (seed.get("commercial_screening") or {}).get(q)
                    if isinstance(seed.get("commercial_screening"), dict)
                    else (
                        seed["commercial_screening"][qi].get("answer")
                        if isinstance(seed.get("commercial_screening"), list) and qi < len(seed["commercial_screening"]) and isinstance(seed["commercial_screening"][qi], dict)
                        else None
                    )
                ) or "Pending local market screening",
                "status": "Unvalidated commercial hypothesis",
            }
            for qi, q in enumerate(_load_commercial_screening_questions())
        ],
        "hypotheses": seed.get("hypotheses", []),
        "geojson": mapping(proj.geom_to_lonlat(site_m)),
        "footprints": footprints,
        "massing_rationale": {
            "orientation": seed.get("orientation", ""),
            "shape_logic": seed.get("shape_logic", ""),
            "volumes": volumes_out,
        },
    }


_BANNED_BOILERPLATE_ROOMS = {
    "arrival threshold commons",
    "core nature encounter hall",
    "applied labs studios",
    "primary public hall commons",
    "cultural archive forum",
}


def _norm_prog_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()


def validate_space_program_uniqueness(projects: list[dict], max_room_jaccard: float = 0.20) -> list[str]:
    """Hard-fail gate ensuring no two projects in a run repeat space programs, buildings, or boilerplate rooms."""
    errors: list[str] = []
    proj_records: list[dict[str, Any]] = []
    seen_buildings: dict[str, str] = {}

    for p in projects:
        rk = p.get("rank", "?")
        title = str(p.get("title") or f"Site #{rk}")
        label = f"Site #{rk} ({title})"
        vols = (p.get("massing_rationale") or {}).get("volumes") or []
        bldg_norms: set[str] = set()
        room_norms: set[str] = set()
        space_norms: set[str] = set()

        for sp in p.get("spaces") or []:
            sn = _norm_prog_name(sp.get("name", ""))
            if sn:
                space_norms.add(sn)
                if sn in _BANNED_BOILERPLATE_ROOMS:
                    errors.append(f"{label} uses banned boilerplate space '{sp.get('name')}'")

        for v in vols:
            vname = str(v.get("name") or "")
            vn = _norm_prog_name(vname)
            if vn:
                bldg_norms.add(vn)
                if vn in seen_buildings and seen_buildings[vn] != label:
                    errors.append(f"Duplicate building name '{vname}' shared by {seen_buildings[vn]} and {label}")
                else:
                    seen_buildings[vn] = label
            for z in v.get("interior_zones") or []:
                role = str(z.get("role") or z.get("category") or "")
                zname = str(z.get("name") or "")
                zn = _norm_prog_name(zname)
                if not zn:
                    continue
                if zn in _BANNED_BOILERPLATE_ROOMS:
                    errors.append(f"{label} '{vname}' uses banned boilerplate room '{zname}'")
                if not _is_tare_role(role) and not _is_tare_role(zname):
                    room_norms.add(zn)

        proj_records.append({
            "label": label,
            "buildings": bldg_norms,
            "rooms": room_norms,
            "spaces": space_norms,
        })

    for i in range(len(proj_records)):
        for j in range(i + 1, len(proj_records)):
            a, b = proj_records[i], proj_records[j]
            if a["spaces"] and b["spaces"] and a["spaces"] == b["spaces"]:
                errors.append(f"Identical spaces[] list shared by {a['label']} and {b['label']}")
            if a["rooms"] and b["rooms"]:
                inter = a["rooms"] & b["rooms"]
                union = a["rooms"] | b["rooms"]
                jaccard = len(inter) / max(1, len(union))
                if jaccard > max_room_jaccard:
                    sample = ", ".join(sorted(inter)[:4])
                    errors.append(
                        f"Space-program room overlap {jaccard*100:.0f}% (>{max_room_jaccard*100:.0f}% limit) "
                        f"between {a['label']} and {b['label']} — shared rooms: {sample}"
                    )
    return errors


def audit_portfolio_diversity(projects: list[dict]) -> list[str]:
    warnings: list[str] = []
    idioms = [p.get("idiom", "").lower() for p in projects]
    if len(set(idioms)) < len(idioms):
        warnings.append(f"Duplicate idioms detected across portfolio: {idioms}")
    regs = [p.get("concept_register", "").lower() for p in projects]
    if len(set(regs)) < min(len(regs), 4):
        warnings.append(f"Low concept_register diversity across portfolio: {regs}")
    for p in projects:
        rk = p.get("rank", "?")
        gfa_val = int(re.sub(r"[^\d]", "", str(p.get("built_gfa", "0"))) or 0)
        if gfa_val > 35000:
            warnings.append(f"Site #{rk} ({p.get('title')}) has inflated built_gfa={gfa_val:,} m² (>35,000 m²); calibrate to 8,000–22,000 m² unless major civic hub.")
        for v in (p.get("massing_rationale") or {}).get("volumes") or []:
            v_gsf = int(v.get("gsf_m2") or re.sub(r"[^\d]", "", str(v.get("area_m2", "0"))) or 0)
            iz = v.get("interior_zones") or []
            has_tare = any(_is_tare_role(z.get("role", "")) for z in iz)
            if v_gsf >= 1000 and not has_tare:
                warnings.append(f"Site #{rk} '{v.get('name')}' ({v_gsf:,} m²) has no Circulation & Tare / BOH & MEP row.")
            for z in iz:
                za = int(z.get("area_m2", 0))
                if not _is_tare_role(z.get("role", "")) and za > 1200:
                    warnings.append(f"Site #{rk} '{v.get('name')}' room '{z.get('name')}' is {za:,} m² (>1,200 m²); split into realistic rooms.")
    return warnings


def _detect_egypt_region(lat: float, lon: float) -> dict[str, Any]:
    """Map (lat, lon) to one of the 6 EGYPT_KNOWLEDGE regional biomes and material palettes."""
    if lat >= 30.65 and lon < 32.1:
        return {
            "name": "Mediterranean North Coast & Delta",
            "epithet": "Calcarenite",
            "climate": "saline sea breeze, high solar radiation, mild coastal humidity",
            "materials": "local calcarenite limestone, lime-pozzolan render, weathered timber louvers, and salt-tolerant coastal flora",
            "passive_air": "cross-ventilation tunnels and wind-catchers oriented to prevailing NW Mediterranean breezes",
            "water_mech": "solar-assisted desalination, roof dew/rain cisterns, and biosaline greywater reed beds",
        }
    if lon >= 32.1 and lat >= 27.6:
        return {
            "name": "Suez Canal & Sinai",
            "epithet": "Sinai Sandstone",
            "climate": "arid maritime-desert transition, strong channel winds, seasonal wadi runoff",
            "materials": "Sinai sandstone, basalt plinths, desert-aggregate concrete, and woven shade canopies",
            "passive_air": "high thermal-mass plinths with shaded wind-scoop courts aligned to N/NW corridor gusts",
            "water_mech": "wadi flash-flood retention swales, cistern storage, and closed-loop greywater irrigation",
        }
    if lon >= 32.5 and lat < 27.6:
        return {
            "name": "Red Sea & Eastern Desert",
            "epithet": "Coral-Stone",
            "climate": "intense solar gain, dry mountain-to-sea breezes, hyper-saline coast",
            "materials": "fossil coral-limestone, granite aggregate, whitewashed thermal walls, and tensile fabric shade",
            "passive_air": "shaded canyon-like breezeways channeling diurnal mountain-sea airflow without heavy AC",
            "water_mech": "zero-brine-discharge solar desalination and xeriscape coastal sabkha buffers",
        }
    if 29.4 <= lat < 30.65 and 30.5 <= lon < 32.1:
        return {
            "name": "Greater Cairo & Nile Core",
            "epithet": "Nile-Silt & Brick",
            "climate": "urban heat island, hot dry summers, Nile-corridor cooling breezes",
            "materials": "kiln-fired clay brick, Nile-silt lime plaster, perforated terracotta screens, and shaded arcades",
            "passive_air": "shaded courtyards, mashrabiya solar screens, and evaporative tree-canopy microclimates",
            "water_mech": "treated greywater bio-swales, permeable paving, and shaded retention basins",
        }
    if lat < 29.4 and lon >= 29.5:
        return {
            "name": "Upper Egypt & Nubia",
            "epithet": "Nubian Vault",
            "climate": "extreme solar intensity, very low humidity, strong diurnal temperature swings",
            "materials": "sun-dried mudbrick vaults, Nubian sandstone, palm-frond trellises, and limewash",
            "passive_air": "catenary vaulted roofs, deep-recessed apertures, and night-flush thermal mass",
            "water_mech": "deep shaded cisterns, subsurface drip irrigation, and Nile-edge riparian filtration",
        }
    return {
        "name": "Western Desert & Oases",
        "epithet": "Kershef Earth",
        "climate": "hyper-arid desert sun, high diurnal swing, wind-blown sand",
        "materials": "rammed desert earth, kershef salt-stone, palm-rib shading, and compacted limestone",
        "passive_air": "sunken thermal courtyards and wind-deflecting earth berms that block sand while trapping cool night air",
        "water_mech": "closed-loop oasis aquifer conservation, dew-harvesting roofs, and biosaline date-palm belts",
    }


_CRITIC_TITLES: dict[str, list[tuple[str, str]]] = {
    "Water": [
        ("The Salt-Mist Cisterns", "Stepped desalination basins and shaded hydrology labs turning coastal brine into living reed gardens"),
        ("Silt & Reed Observatory", "A low-slung water-stewardship campus where open filtration channels thread between research cloisters"),
        ("Tidal Hydrology Cloister", "Porous stone courts and solar stills staging the public life of water recovery and watershed craft"),
        ("The Brine-Garden Commons", "Closed-loop evaporation terraces and wet-lab halls anchored along the hydrological spine"),
    ],
    "Food": [
        ("The Biosaline Terraces", "Shaded wholesale market vaults and salt-tolerant greenhouses cultivating arid-land food security"),
        ("Granary of the Wind", "Cross-ventilated cold-chain halls and agrarian test kitchens under a breathable timber-and-stone canopy"),
        ("Oolitic Shade-Courts", "Productive microclimate courtyards pairing controlled-environment agriculture with a civic tasting hall"),
        ("The Agrarian Colonnade", "A linear harvest promenade linking seed-bank labs, farmer workshops, and solar-cooled storage"),
    ],
    "Sun": [
        ("The Heliotrope Foundry", "Sawtooth solar-fabrication bays and shaded civic courts tuned to harvest harsh desert light"),
        ("Solar Mastaba & Microgrid", "Monolithic thermal-mass walls cradling high-bay clean-tech assembly and vocational studios"),
        ("Louvered Light-Courts", "Deep-recessed limestone cloisters filtering intense glare into cool, daylit engineering workshops"),
        ("The Photovoltaic Cloister", "A stepped clean-tech precinct where overhead solar canopies cast a continuous microclimate of shade"),
    ],
    "Air": [
        ("Wind-Loom Craft Quarter", "Malqaf wind-chimneys and acoustic stone courts cooling regional clay, stone, and timber studios"),
        ("The Malqaf Kilns", "Sculpted thermal-mass chimneys drawing prevailing breezes across maker workshops and gallery foyers"),
        ("Breeze-Canyon Studios", "Narrow shaded breezeways accelerating natural airflow through fabrication halls and artisan residences"),
        ("Limestone Acoustic Courts", "Quiet, wind-tempered craft cloisters pairing traditional material fabrication with public performance"),
    ],
    "People": [
        ("The Civic Shade Spine", "A continuous shaded arcade stitching multimodal transit, a technical school, clinic, and courtyard housing"),
        ("Threshold Forum & School", "Porous neighborhood commons anchored by a sunken market court, digital library, and family clinic"),
        ("The Sunken Bazaar & Commons", "Cross-ventilated civic halls stepping down into planted micro-courts for daily learning and trade"),
        ("Courtyard Neighborhood Loom", "A human-scaled urban weave of shaded transit exchange, vocational labs, and mid-rise apartments"),
    ],
    "Nature": [
        ("Dune-Cut Herbarium", "Half-buried stone research vaults and low-impact eco-suites tucked quietly into restored native contours"),
        ("The Sabkha Sanctuary", "Elevated boardwalks, botany labs, and off-grid thermal lodges framing untouched coastal ecology"),
        ("Riparian Canopy House", "Shaded trailhead orientation, regional dining, and star-gazing courts embedded in restored flora"),
        ("The Living Edge Reserve", "A quiet ecological threshold where habitat science, local culinary craft, and eco-stays coexist"),
    ],
}

_CRITIC_PRECEDENTS: dict[str, str] = {
    "Limestone & Wind-Tower": "Abdel Wahed El-Wakil's coastal limestone courts + Masdar Institute wind-tower microclimates",
    "Earth & Rammed Mass": "Hassan Fathy's New Gourna vaults + Adrère Amellal kershef thermal mass (Siwa)",
    "Timber & Tensile Shade": "Francis Kéré's ventilated double-roof canopies + Bibliotheca Alexandrina coastal civic scale",
    "Steel & Solar Canopy": "Louvre Abu Dhabi perforated solar dome + Jean Nouvel's high-tech desert shading",
    "Vaulted Brick & Courtyard": "Ramses Wissa Wassef Art Centre mudbrick vaults + Bahrain Pearling Path urban breezeways",
}

_IDIOM_TECTONICS: dict[str, str] = {
    "courtyard": "inward-facing perforated cloisters with deep thermal overhangs and planted evaporative wells",
    "terrace": "stepped topographic plinths that step down with the land to shelter outdoor courts from wind",
    "cantilever": "elevated shadow-casting decks hovering lightly above sensitive ground and drainage lines",
    "clustered_compound": "a porous village-scale cluster of discrete volumes linked by narrow, self-shading alleys",
    "bridge": "linear spanned bars and piled decks stitching across ecological edges without sealing the ground",
}

_ARCHETYPE_REASONS: dict[str, str] = {
    "courtyard": "Hollowed courtyard massing shields interior rooms from glare and gusts while creating a cool microclimate well at its core.",
    "crescent": "Curved crescent geometry wraps the leeward court against prevailing wind while maximizing north-facing daylight.",
    "l_shape": "L-shaped wing geometry frames a wind-sheltered arrival plaza and separates public concourses from quiet work bays.",
    "bar": "Slender linear bar proportion keeps every bay within natural cross-ventilation and daylight reach.",
    "pier": "Narrow piled pier alignment touches the water-land edge lightly, preserving natural tidal flow beneath.",
}


# Typology templates keyed by primary force; no "Pavilion" boilerplate, buildings added only per real use.
_FORCE_PROGRAMS: dict[str, dict[str, Any]] = {
    "Water": {
        "title_stem": "Hydro-Ecological Research & Water Campus",
        "subtitle": "Mist-cooled water courts, solar stills, and waterfront dining",
        "tier": "Tier 1: Flagship National Landmark",
        "visit_mode": "Full-Day Waterfront & Public Life",
        "far_range": (0.14, 0.22),
        "b_capex": 1950.0,
        "daily_life": "stroll along mist-cooled stone terraces fed by solar stills, dine beside living reed-bed gardens, explore open-air water channels with family, or launch kayaks at sunset",
        "activities": ["Mist-terrace promenade", "Interactive water-channel courts", "Reed-bed waterfront dining", "Sunset kayak & boat launch"],
        "uses": [
            {"name": "The Mist Cloister & Solar Stills", "use": "Stepped cooling water-courts, interactive watershed channels, and mineral-water tasting bar", "archetype": "courtyard", "floors": 2, "share": 0.48, "zones": [("Shaded Mist & Tasting Court", "Public"), ("Solar Desalination Gallery", "Exhibition"), ("Hydrology Studio", "Research")]},
            {"name": "Reed-Bed Terrace & Waterfront Kitchen", "use": "Waterfront restaurant, coastal ecology gallery, and shaded reading deck", "archetype": "l_shape", "floors": 2, "share": 0.34, "zones": [("Waterfront Dining Hall", "Hospitality"), ("Ecology Exhibition", "Culture"), ("Shaded Reading Terrace", "Commons")]},
            {"name": "Tidal Boat & Kayak Pier", "use": "Water-edge launch dock, paddleboard outfitter, and sunset deck", "archetype": "pier", "floors": 1, "share": 0.18, "bridge": True, "zones": [("Kayak & Boat Dock", "Recreation"), ("Sunset Observation Deck", "Public")]},
        ],
    },
    "Food": {
        "title_stem": "Agro-Ecology & Regional Food Hub",
        "subtitle": "Shaded harvest market, living citrus conservatory, and wood-fired kitchen",
        "tier": "Tier 1: Productive Regional Precinct",
        "visit_mode": "Morning Market to Lantern Dining",
        "far_range": (0.18, 0.26),
        "b_capex": 1620.0,
        "daily_life": "shop the breezy morning farmers' market for dates, figs, and fresh bread, wander through a lush biosaline conservatory, take a regional cooking class, and linger over long-table courtyard dinners at night",
        "activities": ["Morning shaded harvest market", "Walk-through citrus conservatory", "Regional cooking & baking classes", "Lantern-lit courtyard dining"],
        "uses": [
            {"name": "Shaded Spice, Date & Harvest Market Hall", "use": "Breezy vaulted market hall for local growers, bakers, and street-food stalls", "archetype": "bar", "floors": 1, "share": 0.42, "zones": [("Shaded Market Concourse", "Commerce"), ("Artisan Bakery & Street Food", "Hospitality"), ("Solar-Cooled Cellars", "Logistics")]},
            {"name": "The Living Conservatory & Citrus Court", "use": "Walk-through biosaline glasshouse, heirloom seed library, and botanical garden", "archetype": "crescent", "floors": 1, "share": 0.34, "zones": [("Botanical & Citrus Nave", "Public"), ("Heirloom Seed Library", "Culture")]},
            {"name": "The Wood-Fired Tasting Kitchen", "use": "Chef-led regional cooking workshops, tasting terrace, and artisan pantry", "archetype": "courtyard", "floors": 2, "share": 0.24, "zones": [("Open Teaching Kitchens", "Education"), ("Artisan Pantry & Cafe", "Commerce"), ("Courtyard Tasting Terrace", "Hospitality")]},
        ],
    },
    "Sun": {
        "title_stem": "Solar-Thermal Innovation & Civic Precinct",
        "subtitle": "Sun-kiln glass & metal foundry, shaded espresso cloister, and night cinema court",
        "tier": "Tier 1: Clean-Tech & Civic Anchor",
        "visit_mode": "All-Day Craft, Cafe & Night Cinema",
        "far_range": (0.16, 0.24),
        "b_capex": 1780.0,
        "daily_life": "watch glassblowers and metalworkers cast desert-sand glass using concentrated sunlight, grab espresso or wood-fired flatbread in a mist-cooled cloister, browse weekend maker stalls, and stay for open-air sunset cinema powered by the day's sun",
        "activities": ["Sun-kiln glassblowing & metal foundry", "Shaded cloister espresso & flatbread cafe", "Twilight maker & design bazaar", "Solar-powered open-air night cinema"],
        "uses": [
            {"name": "Solar Glass & Metal Foundry", "use": "Open-air sun-kiln glassblowing, cast-bronze craft studio, and shaded public viewing gallery", "archetype": "bar", "floors": 2, "share": 0.56, "zones": [("Sun-Kiln Foundry Floor", "Craft"), ("Shaded Viewing Gallery", "Public"), ("Design & Fabrication Studio", "Enterprise")]},
            {"name": "Sunlit Cloister Cafe & Night Cinema Court", "use": "Shaded courtyard espresso bar, design library, co-working cloister, and evening screening amphitheater", "archetype": "courtyard", "floors": 2, "share": 0.44, "zones": [("Courtyard Cafe & Commons", "Hospitality"), ("Design Library & Co-Working", "Culture"), ("Evening Cinema & Bazaar Court", "Public")]},
        ],
    },
    "Air": {
        "title_stem": "Wind-Cooled Craft & Cultural Quarter",
        "subtitle": "Wind-chimney pottery kilns, shaded studio alleys, and acoustic amphitheater",
        "tier": "Tier 2: Cultural & Craft Precinct",
        "visit_mode": "Full-Day Culture, Craft & Music",
        "far_range": (0.15, 0.23),
        "b_capex": 1700.0,
        "daily_life": "watch potters, weavers, and stone-carvers work inside wind-cooled kiln courts, browse open-studio galleries along breezy alleys, catch live acoustic music at dusk, or stay overnight in an artist loft",
        "activities": ["Open pottery & weaving studios", "Breezy gallery & craft alley walks", "Twilight acoustic amphitheater", "Visiting artists' courtyard lofts"],
        "uses": [
            {"name": "Wind-Chimney Pottery & Weaving Foundry", "use": "Open-studio ceramic kilns, textile looms, and carved-stone workshops cooled by tall malqaf towers", "archetype": "l_shape", "floors": 2, "share": 0.46, "zones": [("Pottery & Kiln Court", "Craft"), ("Textile Loom & Stone Hall", "Production"), ("Craft Gallery & Shop", "Culture")]},
            {"name": "The Acoustic Stone Amphitheater & Gallery", "use": "Shaded outdoor music court, contemporary craft exhibitions, and twilight foyer", "archetype": "courtyard", "floors": 2, "share": 0.34, "zones": [("Exhibition Galleries", "Culture"), ("Shaded Acoustic Court", "Public")]},
            {"name": "Visiting Artists' Courtyard Lofts", "use": "Short-stay studio lofts and rooftop terraces for resident makers and weekend guests", "archetype": "bar", "floors": 3, "share": 0.20, "zones": [("Makers' Guest Lofts", "Hospitality"), ("Shared Rooftop Terrace", "Commons")]},
        ],
    },
    "People": {
        "title_stem": "Civic Mobility, Learning & Neighborhood Hub",
        "subtitle": "Breezy transit arcade, design library, evening tea courts, and courtyard homes",
        "tier": "Tier 1: Civic & Mixed-Use Precinct",
        "visit_mode": "Lively Neighborhood Day-to-Night",
        "far_range": (0.24, 0.33),
        "b_capex": 1680.0,
        "daily_life": "step off a shuttle into a shaded arcade lined with bakeries and bookshops, read or build in the sunlit neighborhood library, visit the garden clinic, and meet friends for evening tea under courtyard trees",
        "activities": ["Shaded arcade & street bakeries", "Sunlit library & kids' maker studio", "Garden wellbeing house", "Evening courtyard tea & music"],
        "uses": [
            {"name": "The Shaded Arcade & Night Market", "use": "Breezy transit concourse lined with bakeries, bike docks, bookshops, and evening tea terraces", "archetype": "bar", "floors": 2, "share": 0.28, "zones": [("Transit & Bike Arcade", "Mobility"), ("Bakeries, Bookshops & Cafes", "Commerce")]},
            {"name": "Neighborhood Design School & Public Library", "use": "Daylit reading hall, kids' maker studio, and shaded study courts", "archetype": "courtyard", "floors": 3, "share": 0.28, "zones": [("Public Reading Hall", "Education"), ("Kids' Maker & Art Studio", "Culture")]},
            {"name": "Wellbeing House & Apothecary", "use": "Community health, physiotherapy, and herbal apothecary around a quiet garden", "archetype": "l_shape", "floors": 2, "share": 0.16, "zones": [("Care & Consultation Suites", "Health"), ("Herbal Apothecary & Garden", "Wellness")]},
            {"name": "Courtyard Garden Residences", "use": "Cross-ventilated apartments above lively ground-floor cafes and artisan shops", "archetype": "courtyard", "floors": 4, "share": 0.28, "zones": [("Courtyard Apartments", "Residential"), ("Ground-Floor Cafes & Shops", "Commerce")]},
        ],
    },
    "Nature": {
        "title_stem": "Biome Conservation & Eco-Hospitality Sanctuary",
        "subtitle": "Pressed-flora herbarium, foragers' terrace, and stargazing eco-suites",
        "tier": "Tier 2: Ecological Sanctuary & Eco-Stay",
        "visit_mode": "Sunrise Trails to Stargazing Eco-Stay",
        "far_range": (0.11, 0.18),
        "b_capex": 1820.0,
        "daily_life": "join a sunrise birding or botanical walk along elevated trails, press native herbs in the herbarium studio, eat hyper-local dishes on an open-air terrace, and stargaze from quiet off-grid eco-suites",
        "activities": ["Sunrise botanical & birding trails", "Herbarium pressing workshops", "Foragers' terrace dining", "Off-grid stargazing eco-suites"],
        "uses": [
            {"name": "The Herbarium & Field Observatory", "use": "Pressed-flora archive, wildlife viewing blinds, and sunrise trailhead", "archetype": "crescent", "floors": 1, "share": 0.34, "zones": [("Herbarium & Botanical Studio", "Culture"), ("Trailhead & Viewing Blind", "Public")]},
            {"name": "Foragers' Kitchen & Tea Terrace", "use": "Open-air regional dining deck serving local herbs, honey, and coastal/desert fare", "archetype": "l_shape", "floors": 1, "share": 0.26, "zones": [("Open-Air Dining Deck", "Hospitality"), ("Artisan Pantry & Terrace", "Commerce")]},
            {"name": "Stargazing Thermal-Mass Eco-Suites", "use": "Off-grid stone and earth guest suites with private sunken fire-courts and roof telescopes", "archetype": "courtyard", "floors": 1, "share": 0.40, "zones": [("Thermal-Mass Guest Suites", "Hospitality"), ("Quiet Stargazing Court", "Wellness")]},
        ],
    },
}

_PORTFOLIO_IDIOMS = ["courtyard", "terrace", "cantilever", "clustered_compound", "bridge"]
_PORTFOLIO_REGISTERS = [
    "Limestone & Wind-Tower",
    "Earth & Rammed Mass",
    "Timber & Tensile Shade",
    "Steel & Solar Canopy",
    "Vaulted Brick & Courtyard",
]


_FORCE_KEY_MAP = {
    "Hydrology & Waterfront": "Water",
    "Solar & Climate Intensity": "Sun",
    "Biodiversity & Ecology": "Nature",
    "Heritage & Culture Gravity": "Air",
    "Civic & Service Deficit": "People",
    "Corridor & Network Connectivity": "Food",
}


_ENGINE_FORCE_VARIANTS: dict[tuple[str, str], list[dict[str, Any]]] = {
    # --- WATER ---
    ("Crystals", "Water"): [
        {"name": "Estuary Marine Museum & Tide Hall", "use": "Coastal specimen galleries, tidal tank hall, and harbor terrace", "archetype": "crescent", "floors": 2, "share": 0.48, "zones": [("Tidal Reef Exhibition Hall", "Culture"), ("Maritime Specimen Gallery", "Culture"), ("Coastal Map & Chart Room", "Education"), ("Harbor View Cafe", "Hospitality"), ("Visitor Orientation Foyer", "Public")]},
        {"name": "Breakwater Boathouse & Rowing Club", "use": "Wooden skiff bays, sailing lockers, and seafront deck", "archetype": "pier", "floors": 1, "share": 0.28, "bridge": True, "zones": [("Skiff & Kayak Launch Bay", "Recreation"), ("Sailors Locker & Gear Loft", "Recreation"), ("Seafront Tea Deck", "Hospitality")]},
        {"name": "Salt-Air Bathhouse & Plunge Courts", "use": "Seawater thermal pools, stone changing vaults, and sun courtyard", "archetype": "courtyard", "floors": 1, "share": 0.24, "zones": [("Seawater Plunge Court", "Wellness"), ("Heated Stone Bath Vault", "Wellness"), ("Linen & Changing Suites", "Hospitality")]},
    ],
    ("Cells", "Water"): [
        {"name": "Solar Desalination & Brine Works", "use": "Solar still bays, mineral salt recovery floor, and water-testing studio", "archetype": "bar", "floors": 2, "share": 0.54, "zones": [("Solar Still Evaporation Hall", "Production"), ("Brine Mineral Recovery Floor", "Production"), ("Water Quality Testing Bench", "Research"), ("Brackish Filtration Tank Room", "Engineering")]},
        {"name": "Reed-Bed Cistern & Hydrology House", "use": "Subterranean runoff cisterns, reed filtration beds, and shaded classroom", "archetype": "stepped_terrace", "floors": 1, "share": 0.46, "zones": [("Stepped Cistern Basin", "Infrastructure"), ("Reed-Bed Monitoring Deck", "Research"), ("Watershed Field Classroom", "Education")]},
    ],
    ("Corals", "Water"): [
        {"name": "Fishermen's Wharf & Ice Auction Hall", "use": "Morning catch auction floor, solar ice plant, and net-mending yard", "archetype": "l_shape", "floors": 1, "share": 0.56, "zones": [("Morning Catch Auction Floor", "Commerce"), ("Solar Flake-Ice Plant", "Logistics"), ("Net-Mending & Boat Repair Yard", "Craft"), ("Cold-Chain Crate Dock", "Logistics")]},
        {"name": "Canal Ferry Terminal & Waterfront Souq", "use": "Electric water-taxi pier, spice stalls, and shaded commuter benches", "archetype": "bar", "floors": 2, "share": 0.44, "zones": [("Ferry Ticketing & Boarding Hall", "Mobility"), ("Waterfront Spice & Fish Stalls", "Commerce"), ("Shaded Commuter Tea Veranda", "Public")]},
    ],
    # --- FOOD ---
    ("Crystals", "Food"): [
        {"name": "Heirloom Citrus & Date Conservatory", "use": "Walk-through orchard nave, date-palm genetics room, and botanical terrace", "archetype": "crescent", "floors": 1, "share": 0.52, "zones": [("Citrus & Fig Orchard Nave", "Public"), ("Heirloom Date Seed Vault", "Culture"), ("Botanical Tasting Veranda", "Hospitality")]},
        {"name": "Wood-Fired Culinary School & Bakery", "use": "Clay-oven baking halls, chef demonstration kitchen, and spice larder", "archetype": "courtyard", "floors": 2, "share": 0.48, "zones": [("Clay-Oven Bread Bakery", "Production"), ("Regional Cooking Teaching Kitchen", "Education"), ("Artisan Olive & Honey Larder", "Commerce"), ("Long-Table Courtyard Dining", "Hospitality")]},
    ],
    ("Cells", "Food"): [
        {"name": "Biosaline Greenhouse & Algae Barn", "use": "Salt-tolerant crop beds, spirulina raceway tanks, and compost yard", "archetype": "bar", "floors": 1, "share": 0.58, "zones": [("Biosaline Crop Propagation Bay", "Production"), ("Algae & Duckweed Raceway Hall", "Production"), ("Soil Salinity & Seed Bench", "Research"), ("Shaded Compost & Mulch Yard", "Logistics")]},
        {"name": "Solar Grain Mill & Oil Press House", "use": "Stone olive press, solar fruit-drying lofts, and cool-earth root cellars", "archetype": "l_shape", "floors": 2, "share": 0.42, "zones": [("Cold-Press Olive & Sesame Mill", "Production"), ("Solar Date & Fig Drying Loft", "Production"), ("Earth-Cooled Root Cellars", "Logistics")]},
    ],
    ("Corals", "Food"): [
        {"name": "Regional Farmers' Market & Wholesale Arcade", "use": "Vaulted grower stalls, weighbridge court, and street-food lane", "archetype": "spine", "floors": 1, "share": 0.56, "zones": [("Growers Produce Market Hall", "Commerce"), ("Street-Food & Roasting Lane", "Hospitality"), ("Cooperative Weighbridge Court", "Logistics"), ("Crate Wash & Sorting Bay", "Logistics")]},
        {"name": "Co-Op Cold Storage & Packaging Depot", "use": "Solar-chilled produce rooms, crate workshop, and grower credit office", "archetype": "bar", "floors": 1, "share": 0.44, "zones": [("Solar-Chilled Produce Vaults", "Logistics"), ("Export Grading & Packing Line", "Production"), ("Growers Co-Op Exchange Office", "Enterprise")]},
    ],
    # --- SUN ---
    ("Crystals", "Sun"): [
        {"name": "Sundial Observatory & Sky Theater", "use": "Solar-arc courtyard, planetarium dome, and night-sky viewing roof", "archetype": "ring", "floors": 2, "share": 0.52, "zones": [("Solar Meridian Courtyard", "Public"), ("Night-Sky Planetarium Chamber", "Culture"), ("Astronomy Instrument Gallery", "Culture"), ("Rooftop Stargazing Deck", "Public")]},
        {"name": "Desert Film Court & Espresso Cloister", "use": "Open-air screening bowl, roastery bar, and shaded reading lounge", "archetype": "courtyard", "floors": 1, "share": 0.48, "zones": [("Open-Air Cinema Amphitheater", "Culture"), ("Desert Roastery & Espresso Bar", "Hospitality"), ("Shaded Film Archive Lounge", "Culture")]},
    ],
    ("Cells", "Sun"): [
        {"name": "Solar-Kiln Glass & Metal Foundry", "use": "Concentrated-sun glassblowing floor, bronze casting pit, and tool shop", "archetype": "bar", "floors": 2, "share": 0.58, "zones": [("Heliostat Glassblowing Floor", "Craft"), ("Cast-Bronze & Iron Foundry Pit", "Craft"), ("Annealing & Polishing Bench", "Production"), ("Makers Material Yard", "Logistics")]},
        {"name": "Thermal-Battery Microgrid & PV Workshop", "use": "Sand-battery heat store, solar-panel assembly bay, and technician school", "archetype": "l_shape", "floors": 1, "share": 0.42, "zones": [("Thermal Sand-Battery Vault", "Engineering"), ("PV Panel Assembly & Repair Bay", "Production"), ("Solar Technician Training Room", "Education")]},
    ],
    ("Corals", "Sun"): [
        {"name": "Solar Canopy EV Depot & Shade Bazaar", "use": "Photovoltaic bus/EV charging spine, weekend design stalls, and tea kiosks", "archetype": "spine", "floors": 1, "share": 0.54, "zones": [("Solar EV & Shuttle Charging Spine", "Mobility"), ("Weekend Makers Bazaar Court", "Commerce"), ("Shaded Drivers Tea Kiosks", "Hospitality")]},
        {"name": "Co-Working Solar Loft & Print Co-Op", "use": "Daylit shared studios, risograph & textile print shop, and meeting rooms", "archetype": "courtyard", "floors": 2, "share": 0.46, "zones": [("Daylit Shared Maker Desks", "Enterprise"), ("Print & Textile Bindery Co-Op", "Craft"), ("Community Meeting Veranda", "Public")]},
    ],
    # --- AIR ---
    ("Crystals", "Air"): [
        {"name": "Acoustic Stone Music Hall & Courtyard", "use": "Wind-cooled recital chamber, outdoor performance bowl, and instrument museum", "archetype": "stepped_terrace", "floors": 2, "share": 0.54, "zones": [("Recital & Oud Chamber Hall", "Culture"), ("Acoustic Stone Performance Bowl", "Public"), ("Folk Instrument Collection", "Culture"), ("Twilight Foyer & Tea Bar", "Hospitality")]},
        {"name": "Visiting Artists' Wind-Tower Lofts", "use": "Residency studio suites, rooftop sketching terraces, and shared kiln yard", "archetype": "bar", "floors": 3, "share": 0.46, "zones": [("Resident Artist Studio Lofts", "Hospitality"), ("Shared Rooftop Sketch Terrace", "Commons"), ("Visiting Fellows Reading Room", "Culture")]},
    ],
    ("Cells", "Air"): [
        {"name": "Malqaf Pottery Kilns & Textile Looms", "use": "Wind-chimney ceramic studios, natural-dye vats, and jacquard weaving floor", "archetype": "l_shape", "floors": 2, "share": 0.56, "zones": [("Wind-Cooled Clay Wheel Hall", "Craft"), ("Natural-Dye & Wool Washing Court", "Craft"), ("Hand-Loom Weaving Floor", "Production"), ("Glaze & Firing Kiln Yard", "Production")]},
        {"name": "Earth-Block & Lime-Plaster Carpentry Yard", "use": "Compressed-earth press shed, timber joinery benches, and sample library", "archetype": "bar", "floors": 1, "share": 0.44, "zones": [("Compressed Earth-Block Press Bay", "Production"), ("Timber & Mashrabiya Joinery Shop", "Craft"), ("Regional Stone & Plaster Library", "Education")]},
    ],
    ("Corals", "Air"): [
        {"name": "Breezeway Craft Souq & Apprenticeship Arcade", "use": "Cross-ventilated artisan storefronts, repair stalls, and guild hall", "archetype": "spine", "floors": 2, "share": 0.58, "zones": [("Artisan Storefront Breezeway", "Commerce"), ("Leather, Brass & Wood Repair Stalls", "Craft"), ("Regional Craft Guild Hall", "Public")]},
        {"name": "Wind-Catcher Hostel & Makers' Commons", "use": "Budget youth hostel dorms, shared bike workshop, and breezy roof kitchen", "archetype": "courtyard", "floors": 3, "share": 0.42, "zones": [("Youth & Backpacker Dorm Suites", "Hospitality"), ("Shared Bike & Gear Repair Court", "Mobility"), ("Breezy Rooftop Communal Kitchen", "Commons")]},
    ],
    # --- PEOPLE ---
    ("Crystals", "People"): [
        {"name": "Public Design Library & Storytelling Hall", "use": "Daylit reading rooms, children's story amphitheater, and bookshop cafe", "archetype": "courtyard", "floors": 3, "share": 0.52, "zones": [("Main Daylit Reading Hall", "Education"), ("Childrens Storytelling Bowl", "Culture"), ("Neighborhood Bookshop & Cafe", "Commerce"), ("Quiet Study Cloister", "Education")]},
        {"name": "Civic Garden Theater & Community Plaza", "use": "Multi-purpose town hall, youth sports court, and evening tea colonnade", "archetype": "fan", "floors": 2, "share": 0.48, "zones": [("Town Hall & Civic Stage", "Public"), ("Shaded Youth Sports Court", "Recreation"), ("Evening Tea & Chess Colonnade", "Public")]},
    ],
    ("Cells", "People"): [
        {"name": "Vocational Trade School & Repair Workshop", "use": "Electrical/plumbing bays, appliance repair co-op, and drafting classrooms", "archetype": "bar", "floors": 2, "share": 0.56, "zones": [("Solar & Electrical Trade Bay", "Education"), ("Community Tool & Repair Workshop", "Craft"), ("Drafting & Digital Fabrication Lab", "Education"), ("Apprentice Locker & Break Court", "Commons")]},
        {"name": "Garden Family Clinic & Herbal Apothecary", "use": "Primary care suites, physiotherapy courtyard, and medicinal herb dispensary", "archetype": "l_shape", "floors": 2, "share": 0.44, "zones": [("Primary Care Consultation Suites", "Health"), ("Shaded Physiotherapy Courtyard", "Wellness"), ("Medicinal Herb Dispensary", "Health")]},
    ],
    ("Corals", "People"): [
        {"name": "Intermodal Transit Arcade & Night Market", "use": "Regional bus/microbus bays, bike docks, bakeries, and evening stalls", "archetype": "spine", "floors": 2, "share": 0.48, "zones": [("Bus & Microbus Boarding Arcade", "Mobility"), ("Commuter Bakery & Newsstand Row", "Commerce"), ("Night Market Lantern Plaza", "Commerce")]},
        {"name": "Courtyard Neighborhood Apartments & Creche", "use": "Cross-ventilated family flats, ground-floor daycare, and shaded play court", "archetype": "courtyard", "floors": 4, "share": 0.52, "zones": [("Cross-Ventilated Family Flats", "Residential"), ("Ground-Floor Neighborhood Creche", "Education"), ("Shaded Residents Play Court", "Public")]},
    ],
    # --- NATURE ---
    ("Crystals", "Nature"): [
        {"name": "Desert & Wetland Herbarium & Birding Tower", "use": "Pressed-flora archive, timber birding blinds, and sunrise trailhead", "archetype": "crescent", "floors": 2, "share": 0.48, "zones": [("Pressed-Flora Herbarium Room", "Culture"), ("Elevated Birding Blind Gallery", "Public"), ("Sunrise Trailhead & Map Desk", "Public")]},
        {"name": "Thermal-Mass Stargazing Eco-Lodges", "use": "Off-grid rammed-earth guest suites with private sunken fire-courts", "archetype": "courtyard", "floors": 1, "share": 0.52, "zones": [("Rammed-Earth Guest Suites", "Hospitality"), ("Sunken Fire-Pit & Tea Court", "Hospitality"), ("Quiet Star-Watching Terrace", "Wellness")]},
    ],
    ("Cells", "Nature"): [
        {"name": "Native Nursery & Seed-Bank Field Station", "use": "Drought-native propagation beds, wildlife vet clinic, and ranger bunkhouse", "archetype": "bar", "floors": 1, "share": 0.56, "zones": [("Native Flora Propagation House", "Production"), ("Wildlife Rescue & Vet Room", "Health"), ("Seed-Bank Cold Storage Room", "Research"), ("Field Rangers Gear & Bunk Room", "Commons")]},
        {"name": "Reclaimed-Stone Ecology Lab & Field Kitchen", "use": "Soil/water sample benches, visiting researchers dining room, and map loft", "archetype": "l_shape", "floors": 1, "share": 0.44, "zones": [("Soil & Biodiversity Bench Hall", "Research"), ("Field Researchers Mess & Kitchen", "Hospitality"), ("GIS & Drone Mapping Loft", "Research")]},
    ],
    ("Corals", "Nature"): [
        {"name": "Trailhead Cycling Outpost & Foragers' Kitchen", "use": "E-bike rental dock, guided-hike briefing court, and seasonal herb kitchen", "archetype": "l_shape", "floors": 1, "share": 0.54, "zones": [("Trailhead Bike & Hike Outpost", "Recreation"), ("Foragers Seasonal Herb Kitchen", "Hospitality"), ("Local Honey & Spice Pantry", "Commerce")]},
        {"name": "Eco-Campground Bathhouse & Shade Pergolas", "use": "Low-impact tent decks, solar-heated shower house, and communal hearth", "archetype": "fan", "floors": 1, "share": 0.46, "zones": [("Solar-Heated Camp Bathhouse", "Hospitality"), ("Communal Campfire Hearth Court", "Public"), ("Rangers Check-In & First-Aid Post", "Public")]},
    ],
}


def _build_rooms_with_tare(base_zones: list[tuple[str, str]], vgfa: int) -> list[dict[str, Any]]:
    """Expand a building's base rooms into realistic areas plus mandatory Circulation & Tare / BOH & MEP rows."""
    circ_m2 = max(150, int(round(vgfa * 0.14 / 10.0) * 10))
    boh_m2 = max(100, int(round(vgfa * 0.08 / 10.0) * 10))
    net_m2 = max(200, vgfa - circ_m2 - boh_m2)
    per_room = max(150, int(round((net_m2 / max(1, len(base_zones))) / 10.0) * 10))
    rooms = [{"name": zn, "role": zr, "area_m2": per_room} for zn, zr in base_zones]
    rooms.append({"name": "Circulation & Tare", "role": "Circulation & Tare", "area_m2": circ_m2})
    rooms.append({"name": "BOH & MEP", "role": "BOH & MEP", "area_m2": boh_m2})
    return rooms


def synthesize_seeds_from_stage_a(stage_a: dict, data_dir: Path | None = None) -> list[dict]:
    """Retired: use Ollama or independently authored proposal seeds."""
    raise RuntimeError(
        "The rule-based proposal generator is retired: its fixed templates and "
        "unsupported force mappings can misrepresent site evidence. "
        "Use Ollama or supply independently authored proposal seeds. "
        "See archive/RETIRED_PROPOSAL_GENERATOR.md."
    )


def main():
    ap = argparse.ArgumentParser(description="NEST Stage B Hybrid Seed Expander & Dynamic Synthesizer")
    ap.add_argument("--run-dir", type=Path, required=True, help="Run output directory containing intermediates/stage_a_summary.json")
    ap.add_argument("--seeds-dir", type=Path, default=None, help="Optional directory with site_*_seed.json files")
    ap.add_argument("--seed-file", type=Path, default=None, help="Optional single JSON file containing list of site seeds")
    ap.add_argument("--data-dir", type=Path, default=None, help="Optional GIS plot folder for extra context")
    ap.add_argument("--no-rag", action="store_true", help="Disable NEST-Portable-RAG-v3 code & precedent citations")
    args = ap.parse_args()

    stage_a_path = args.run_dir / "intermediates" / "stage_a_summary.json"
    if not stage_a_path.exists():
        raise FileNotFoundError(f"Missing {stage_a_path}")
    stage_a = json.loads(stage_a_path.read_text(encoding="utf-8"))
    if not stage_a.get("plot_boundary_geojson"):
        plot_boundary = read_plot_boundary(args.data_dir)
        if plot_boundary is not None:
            stage_a["plot_boundary_geojson"] = mapping(plot_boundary)
    if not stage_a.get("data_extent_geojson"):
        data_extent = read_data_extent(args.data_dir)
        if data_extent is not None:
            stage_a["data_extent_geojson"] = mapping(data_extent)

    seeds: list[dict] = []
    if args.seed_file and args.seed_file.exists():
        seeds = json.loads(args.seed_file.read_text(encoding="utf-8"))
    elif args.seeds_dir and args.seeds_dir.exists():
        seed_files = sorted(args.seeds_dir.glob("site_*_seed.json"))
        if seed_files:
            for sf in seed_files:
                seeds.append(json.loads(sf.read_text(encoding="utf-8")))
    if not seeds:
        raise ValueError(
            f"No agent-authored seed files found in {args.seeds_dir or (args.run_dir / 'intermediates' / 'seeds')}. "
            "Stage B requires bespoke site_1_seed.json..site_5_seed.json authored from intermediates/stage_a_agent_brief.md."
        )

    rb = None
    if args.data_dir and ((args.data_dir / "dataset-inventory.json").exists() or (args.data_dir / "rasters").exists()):
        try:
            from raster_ground_truth import RasterBundle
            rb = RasterBundle(args.data_dir)
        except Exception:
            rb = None

    seeds.sort(key=lambda s: int(s["rank"]))
    projects = []
    for seed in seeds:
        try:
            projects.append(build_project_from_seed(seed, stage_a, raster_bundle=rb))
        except SiteOutsideLimit as exc:
            print(f"[Site rejected] {exc}")
    if not projects:
        raise ValueError("No projects remain within the 500 m margin. Review the rejected sites or analyze another plot.")
    for project in projects:
        coverage = project.get("site_coverage") or {}
        if coverage.get("message"):
            print(f"[Coverage warning] Project #{project['rank']}: {coverage['message']}")

    div_warnings = audit_portfolio_diversity(projects)
    for w in div_warnings:
        print(f"[Diversity Warn] {w}")

    # Hard-fail Space-Program Uniqueness Gate (0 duplicate buildings, <=20% non-tare room Jaccard, 0 boilerplate rooms)
    sp_errors = validate_space_program_uniqueness(projects)
    if sp_errors:
        detail = "\n  - ".join(sp_errors)
        raise ValueError(f"Space-Program Uniqueness Gate FAILED ({len(sp_errors)} violations):\n  - {detail}")

    plot_lbl = stage_a.get("plot_label", args.run_dir.name)
    if not args.no_rag:
        try:
            from nest_rag_client import batch_dual_search, build_stage_b_queries
            rag_items = []
            for p in projects:
                cq, rq = build_stage_b_queries(p, plot_lbl)
                rag_items.append({"key": str(p["rank"]), "code_query": cq, "ref_query": rq})
            rag_res = batch_dual_search(rag_items, k_codes=3, k_refs=3)
            by_key = {str(r["key"]): r for r in rag_res}
            for p in projects:
                hit = by_key.get(str(p["rank"]))
                if hit:
                    p["rag_citations"] = {
                        "codes": hit.get("codes") or [],
                        "precedents": hit.get("precedents") or [],
                    }
            print(f"[Stage B RAG] Attached cited Egyptian codes & precedents to {len(by_key)}/{len(projects)} projects")
        except Exception as exc:
            print(f"[Stage B RAG] Skipped ({exc})")

    out_path = args.run_dir / "stage_b_projects.json"
    out_path.write_text(json.dumps(projects, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[Stage B Builder] Built {len(projects)} reconciled projects -> {out_path}")

    # Export standalone QGIS/CAD-ready landscape_zones.geojson
    try:
        from landscape_zoning import export_landscape_zones_geojson
        lz_gj = export_landscape_zones_geojson(args.run_dir, projects)
        print(f"[Stage B Builder] Exported GIS landscape zones -> {lz_gj.name}")
    except Exception as exc:
        print(f"[Stage B Builder] Skipped landscape_zones.geojson export ({exc})")

    # Export standalone space_program.json & space_program.csv
    sp_projects = []
    sp_csv_rows = []
    for p in projects:
        vols = (p.get("massing_rationale") or {}).get("volumes") or []
        p_gsf = sum(int(v.get("gsf_m2") or re.sub(r"[^\d]", "", str(v.get("area_m2", "0"))) or 0) for v in vols)
        p_tare = sum(int(v.get("tare_m2", 0)) for v in vols)
        p_nsf = max(0, p_gsf - p_tare)
        sp_projects.append({
            "rank": p["rank"],
            "title": p["title"],
            "area_feddans": p.get("area_feddans"),
            "total_gsf_m2": p_gsf,
            "total_nsf_m2": p_nsf,
            "total_tare_m2": p_tare,
            "nsf_gsf_pct": round((p_nsf / max(1, p_gsf)) * 100.0, 1),
            "buildings": [
                {
                    "name": v.get("name"),
                    "use": v.get("use", ""),
                    "height_floors": v.get("height_floors", ""),
                    "gsf_m2": int(v.get("gsf_m2") or 0),
                    "nsf_m2": int(v.get("nsf_m2") or 0),
                    "tare_m2": int(v.get("tare_m2") or 0),
                    "nsf_gsf_pct": v.get("nsf_gsf_pct", 100.0),
                    "rooms": v.get("interior_zones") or [],
                }
                for v in vols
            ],
        })
        for v in vols:
            v_gsf = int(v.get("gsf_m2") or re.sub(r"[^\d]", "", str(v.get("area_m2", "0"))) or 0)
            v_nsf = int(v.get("nsf_m2", v_gsf))
            v_tare = int(v.get("tare_m2", 0))
            for z in v.get("interior_zones") or []:
                sp_csv_rows.append({
                    "plot": plot_lbl,
                    "site_rank": p["rank"],
                    "project_title": p["title"],
                    "building": v.get("name", ""),
                    "building_gsf_m2": v_gsf,
                    "building_nsf_m2": v_nsf,
                    "building_tare_m2": v_tare,
                    "nsf_gsf_pct": v.get("nsf_gsf_pct", 100.0),
                    "room_name": z.get("name", ""),
                    "role": z.get("role", ""),
                    "is_tare": _is_tare_role(z.get("role", "")),
                    "area_m2": int(z.get("area_m2", 0)),
                })
    sp_json_path = args.run_dir / "space_program.json"
    sp_json_path.write_text(json.dumps({"plot": plot_lbl, "projects": sp_projects}, indent=2, ensure_ascii=False), encoding="utf-8")
    sp_csv_path = args.run_dir / "space_program.csv"
    if sp_csv_rows:
        with open(sp_csv_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=list(sp_csv_rows[0].keys()))
            writer.writeheader()
            writer.writerows(sp_csv_rows)
    print(f"[Stage B Builder] Exported space program -> {sp_json_path.name} & {sp_csv_path.name} ({len(sp_csv_rows)} room rows)")

    rep_path = args.run_dir / "NEST_Executive_Report.md"
    lines = [
        f"# NEST Executive Report — {plot_lbl}",
        "",
        "> **Approach:** Site-led proposals may draw on one or more engine lenses, with evidence-first space and financial briefs.",
        "",
        "## Engine-by-Engine Projects",
        "",
        "| Engine | Projects Proposed |",
        "| :--- | :---: |",
    ]
    for eng_nm in ("Crystals", "Cells", "Corals"):
        ep = [p for p in projects if p.get("engine") == eng_nm]
        lines.append(f"| **{eng_nm} Engine** | {len(ep)} |")
    lines += [
        "",
        "## Portfolio Overview",
        "",
        "**Financial feasibility: Not yet established.** Costs and revenue are illustrative, unverified estimates. IRR and ROI have not been calculated; simple payback omits taxes, financing and other costs.",
        "",
        "### Information to collect or verify for a financial study",
        "",
        *[f"- {item}" for item in REQUIRED_FINANCIAL_EVIDENCE],
        "",
        "**Teaching example, not a project forecast:** An initial investment of $1,000,000 followed by five annual net receipts of $300,000 has an IRR of approximately 15.24%. This ignores taxes, financing and other real-world details; it does not establish feasibility. Open `financial_irr_demo.html` to explore the example.",
        "",
        "| Rank | Project | Idiom & Register | Area (Fed.) | Built GFA (FAR) | Buildings | CapEx | IRR | Payback |",
        "| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for p in projects:
        fin = p.get("fin") or {}
        vols = (p.get("massing_rationale") or {}).get("volumes") or []
        gfa_num = int(str(p.get("built_gfa", "0")).replace("m²", "").replace(",", "").strip() or 0)
        far_pct = (gfa_num / max(float(p.get("area_m2", 1)), 1.0)) * 100.0
        lines.append(
            f"| #{p['rank']} | **{p['title']}** | {p.get('idiom', '—')} · {p.get('concept_register', '—')} | {p['area_feddans']} | {p['built_gfa']} ({far_pct:.1f}%) | {len(vols)} | {fin.get('capex', '—')} | {fin.get('irr', '—')} | {fin.get('payback', '—')} |"
        )
    for p in projects:
        exp = p.get("experience_arc") or {}
        fin = p.get("fin") or {}
        vols = (p.get("massing_rationale") or {}).get("volumes") or []
        ts = p.get("thesis_summary") or {}
        er = p.get("engine_reasoning") or {}
        et = p.get("engine_trace") or {}
        synth_note = et.get("synthesis_note", "") if isinstance(et, dict) else str(et)
        lines += [
            "",
            "---",
            "",
            f"## Site #{p['rank']}: {p['title']}",
            f"*{p.get('subtitle', '')}* — **{p['area_feddans']} feddans** (`{p['lat']:.5f}, {p['lon']:.5f}`)",
            "",
            f"- **Site Selection & GIS Rationale:** {ts.get('why_here', '')} *(Candidate analysis: {p.get('engine', 'Crystals')} · Access: {p.get('access', '—')}/100)*",
            f"- **Selected engine lenses:** {', '.join(str(x).title() for x in p.get('engine_lenses') or []) or 'Not specified'}; candidate analysis source: {p.get('engine', '—')}.",
        ]
        if (p.get("site_coverage") or {}).get("message"):
            coverage = p["site_coverage"]
            lines.append(f"- **Site coverage warning:** {coverage['message']} Outside area: {coverage.get('outside_area_m2') if coverage.get('outside_area_m2') is not None else 'Unknown'} m².")
        if p.get("context_warnings"):
            lines.append("- **Evidence review needed (non-blocking):** " + " ".join(str(w) for w in p["context_warnings"]))
        if er.get("lead") or er.get("peers"):
            lines.append("")
            lines.append("### Engine Reasoning (First-Person Trace)")
            if er.get("lead"):
                lines.append(f"- **{p.get('engine', 'Lead')} (Lead):** {er['lead']}")
            peers = er.get("peers") or {}
            for pk, pv in peers.items():
                if pv:
                    lines.append(f"- **{pk.title()} (Peer):** {pv}")
            lines.append("")
        elif synth_note:
            lines.append(f"- **Engine Synthesis:** {synth_note}")
        lines += [
            f"- **Architectural Thesis:** {ts.get('gesture_line', '')} — {p.get('thesis_detailed', '')}",
            f"- **Orientation & Massing:** {(p.get('massing_rationale') or {}).get('orientation', '')} {(p.get('massing_rationale') or {}).get('shape_logic', '')}",
            "",
            "### Spatial Experience",
        ]
        for mi, m in enumerate(exp.get("journey") or [], 1):
            lines.append(f"{mi}. **{m.get('moment', f'Moment {mi}')}:** {m.get('detail', '')}")
        lines += [
            "",
            "### Use-Driven Building Program",
            "",
            "| Building | Primary Use | Height / Floors | GFA | Shape Rationale |",
            "| :--- | :--- | :---: | :---: | :--- |",
        ]
        for v in vols:
            lines.append(f"| **{v.get('name')}** | {v.get('use', '')} | {v.get('height_floors', '—')} | {v.get('area_m2', '—')} | {v.get('shape_reason', '—')} |")
        lines += [
            "",
            "### Landscape Zones & Two-Way Nature Integration",
            f"- **Landscape Breakdown:** " + " · ".join(f"{z['id']} {z['name']} ({z['share_pct']}%)" for z in (p.get("landscape_zones") or [])),
            f"- **Nature → Building:** {p.get('nature_to_bldg', '')}",
            f"- **Building → Nature:** {p.get('bldg_to_nature', '')}",
            "",
            "### Investment & CapEx Summary",
            f"- **Financial feasibility:** {fin.get('feasibility_status', 'Not yet established')} · {fin.get('estimate_status', 'Illustrative estimates; inputs and assumptions are unverified')}.",
            f"- **Estimated CapEx:** `{fin.get('capex', '—')}` ({fin.get('capex_split', '—')}) · **Estimated revenue:** `{fin.get('rev', '—')}` · **IRR:** `{fin.get('irr', '—')}` · **Simple payback:** `{fin.get('payback', '—')}`",
            f"- **Method:** {fin.get('financial_method', '')} Assumptions: `{fin.get('assumptions', {})}`.",
            f"- **Scenarios:** {fin.get('scenarios', '—')}",
        ]
        cs_items = p.get("commercial_screening") or []
        if cs_items:
            lines += ["", "### Commercial Viability Screening *(Unvalidated Hypotheses)*"]
            for csi, cs in enumerate(cs_items, 1):
                lines.append(f"{csi}. **{cs['question']}** — {cs['answer']}")
        if p.get("rag_citations"):
            try:
                from nest_rag_client import format_stage_b_rag_markdown
                lines.extend(format_stage_b_rag_markdown(p.get("rag_citations")))
            except Exception:
                pass
    rep_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"[Stage B Builder] Wrote Evidence-First report -> {rep_path}")


if __name__ == "__main__":
    main()
