"""Run NEST by plot ID, using local Ollama to author new proposal seeds."""
import argparse
from http.client import HTTPConnection, HTTPException
import itertools
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from shapely.geometry import shape

ROOT = Path(__file__).resolve().parent
PORTABLE_ROOT = Path("G:/Nest/NEST 2.2 Portable")
PLOT_PATTERN = re.compile(r"NEST-(-?\d{1,4})-(-?\d{1,4})")
ENGINES = {"crystals", "cells", "corals"}
DESIGN_OPTIONS = (
    ("courtyard", "Vaulted Brick & Courtyard"),
    ("terrace", "Limestone & Wind-Tower"),
    ("cantilever", "Timber & Tensile Shade"),
    ("clustered_compound", "Steel & Solar Canopy"),
    ("bridge", "Earth & Rammed Mass"),
)
TEXT_FIELDS = (
    "title", "subtitle", "nature_hero", "program", "why_here", "form", "materials",
    "daily_use", "ecological_limits", "monitoring", "revenue_hypothesis",
)
JOURNEY_THEMES = (
    "arrival_threshold", "core_nature_encounter", "atmosphere_architectural_identity",
    "secondary_activities_trails", "dining_retail", "stay_overnight",
)
REQUIRED_JOURNEY_THEMES = frozenset(JOURNEY_THEMES[:3])
SEED_SCHEMA = {
    "type": "object",
    "properties": {
        **{field: {"type": "string"} for field in TEXT_FIELDS},
        "engine_lenses": {"type": "array", "items": {"type": "string", "enum": ["crystals", "cells", "corals"]}},
        "engine_lens_rationale": {"type": "string"},
        "buildings": {"type": "array", "minItems": 1, "items": {
            "type": "object", "properties": {
                "name": {"type": "string"}, "use": {"type": "string"},
                "area_m2": {"type": "integer", "minimum": 1}, "floors": {"type": "integer", "minimum": 1},
                "archetype": {"type": "string", "enum": ["ring", "crescent", "stepped_terrace", "spine", "fan", "courtyard", "l_shape", "pier", "bar"]},
                "rooms": {"type": "array", "minItems": 1, "items": {"type": "string"}}},
            "required": ["name", "use", "area_m2", "floors", "archetype", "rooms"], "additionalProperties": False}},
        "journey": {"type": "array", "minItems": 3, "maxItems": 7, "items": {
            "type": "object", "properties": {"theme": {"type": "string", "enum": list(JOURNEY_THEMES)}, "moment": {"type": "string"}, "detail": {"type": "string"}},
            "required": ["theme", "moment", "detail"], "additionalProperties": False}},
    },
    "required": [*TEXT_FIELDS, "buildings", "journey"],
    "additionalProperties": False,
}


def plot_id(value):
    value = value.strip().upper()
    match = PLOT_PATTERN.fullmatch(value)
    if match is None:
        raise ValueError("Use a NEST grid ID, for example NEST--87-647.")
    return f"NEST-{int(match[1])}-{int(match[2])}"


def ollama_request(port, endpoint, payload=None):
    if not 1 <= port <= 65535:
        raise ValueError("Ollama port must be between 1 and 65535.")
    connection = HTTPConnection("127.0.0.1", port, timeout=5 if payload is None else 1200)
    try:
        if payload is None:
            connection.request("GET", f"/api/{endpoint}")
        else:
            connection.request("POST", f"/api/{endpoint}", json.dumps(payload).encode(),
                               {"Content-Type": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                detail = response.read(1500).decode(errors="replace")
                raise OSError(f"Ollama returned HTTP {response.status}: {detail}")
            return json.load(response)
    except HTTPException as exc:
        raise OSError(f"Ollama request failed: {exc}") from exc
    finally:
        connection.close()


def list_models(port):
    return [item["name"] for item in ollama_request(port, "tags").get("models", [])]


def choose_candidates(summary):
    pool = summary["candidate_pool"]
    if not pool:
        raise ValueError("Stage A has no candidates for automated seed authoring.")
    ranked = {c["site_rank"]: i for i, c in enumerate(summary["top_5_candidates"])}
    geometries = [shape(c["boundary"]["geojson"]) for c in pool]
    portfolios = itertools.combinations(range(len(pool)), min(5, len(pool)))
    def cost(group):
        overlap = sum(geometries[i].intersection(geometries[j]).area /
                      min(geometries[i].area, geometries[j].area)
                      for i, j in itertools.combinations(group, 2))
        priority = sum(ranked.get(pool[i]["site_rank"], len(ranked) + i) for i in group)
        return round(overlap, 5), priority
    selected = min(portfolios, key=cost)
    return [pool[i] for i in sorted(selected, key=lambda i: ranked.get(pool[i]["site_rank"], len(ranked) + i))]


def quantitative_claim_warnings(design):
    """Flag claims for review; presence of a number is not proof of an error."""
    fields = ("why_here", "form", "materials", "ecological_limits", "monitoring", "revenue_hypothesis")
    with_numbers = [field.replace("_", " ") for field in fields if re.search(r"\d", str(design.get(field, "")))]
    if not with_numbers:
        return []
    return ["Verify numerical claims in " + ", ".join(with_numbers) + " against site evidence; numbers may be design hypotheses, not measured facts."]


def model_design(candidate, title, brief, option, model, port, options, plot_telemetry=None):
    evidence = {
        key: candidate.get(key) for key in
        ("site_rank", "dominant_engine", "terrain_class", "force_scores", "accessibility", "nat_dist_m")
    }
    evidence["mapped_features"] = candidate.get("gis_evidence", {}).get("map_feature_pointers", [])
    evidence["candidate_area_m2"] = (candidate.get("boundary") or {}).get("area_m2")
    evidence["flags"] = candidate.get("flags") or {}
    evidence["site_coverage"] = candidate.get("site_coverage")
    evidence["engine_scores"] = candidate.get("engine_scores") or {}
    evidence["score_drivers"] = candidate.get("gis_evidence", {}).get("top_drivers_by_engine", {})
    if plot_telemetry:
        evidence["plot_telemetry"] = {
            key: plot_telemetry[key] for key in ("dem_slope", "climate_tmy", "demographics", "agriculture_context")
            if key in plot_telemetry
        }
    engine_principles = {
        "crystals": "Develop around, in, or at site-specific points of interest.",
        "cells": "Adapt a specific site or contextual element to unlock its potential.",
        "corals": "Connect site elements through a beneficial relationship.",
    }
    lead_engine = str(candidate.get("dominant_engine") or "").lower()
    prompt = {
        "plot": title, "candidate": evidence,
        "massing_idiom": option[0], "material_register_for_study": option[1],
        "nest_guidance": {
            "engine": engine_principles.get(lead_engine, "Explain the selected engine's site-specific role."),
            "engine_lenses": engine_principles,
            "experience": "Create a distinctive project-specific experience in which nature is central, and show everyday human activities.",
            "landscape": "Consider what should be protected, restored, or used, and how the proposal affects the site.",
            "evidence": "Scores and named drivers are analysis signals, not verified site facts or proof of demand, performance, or resource use. Distinguish observations from unverified design assumptions.",
        },
    }
    if brief and brief.strip():
        prompt["design_brief"] = brief
    messages = [
        {"role": "system", "content": (
            "Propose one original, buildability-unverified design for the supplied NEST candidate. "
            "Use the requested massing idiom as a conceptual direction. Cite only supplied GIS facts "
            "in why_here. Treat building materials as tests, not verified sources. "
            "Do not invent numerical environmental limits, measured performance, legal setbacks, or site facts. "
            "Identify missing evidence and describe design targets as unverified proposals. "
            "The candidate's engine is an analysis source, not a restriction on the design. A project may use "
            "one engine lens, several lenses, or leave the lenses unspecified if uncertain. Do not force or "
            "exclude a combination. If supported by the evidence, provide engine_lenses and explain the "
            "contribution of each selected lens in engine_lens_rationale. "
            "Describe ordinary resident use, a monitoring activity, an ecological limit, and a revenue "
            "hypothesis rather than a forecast. Choose the number of buildings and rooms according to the "
            "site, program and concept, without a prescribed count. For each building provide its name, use, "
            "conceptual gross area in square metres, floors, archetype and named rooms. Treat areas and floor "
            "counts as unverified design assumptions. Keep descriptions short. Use plain text and no HTML. "
            f"Return only a JSON object with these exact string keys: {', '.join(TEXT_FIELDS)}. "
            "Include buildings and journey as 3 to 7 project-specific "
            "visitor moments, usually 4 to 6. Each item has a theme, a short moment title and detail. "
            "Include at least one moment for each mandatory experience theme: arrival_threshold, core_nature_encounter, "
            "and atmosphere_architectural_identity. The secondary_activities_trails, dining_retail and "
            "stay_overnight themes are optional. A theme may contain multiple moments; optional themes may "
            "have none. Keep the total across all themes between 3 and 7."
        )},
        {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
    ]
    context_warnings = []
    if (candidate.get("site_coverage") or {}).get("message"):
        context_warnings.append(candidate["site_coverage"]["message"])
    if not evidence["mapped_features"]:
        context_warnings.append("Mapped site features were unavailable in the proposal context; review the full Stage A evidence.")
    if not evidence.get("force_scores"):
        context_warnings.append("Stage A pillar scores were unavailable in the proposal context.")
    if not plot_telemetry:
        context_warnings.append("Plot-level terrain and climate telemetry was unavailable in the proposal context.")
    elif "pending" in str((plot_telemetry.get("dem_slope") or {}).get("provenance", "")).lower():
        context_warnings.append("Terrain slope in Stage A is marked pending; verify terrain before relying on it.")
    # This is a conservative character-based warning, not an exact model token count.
    estimated_input = sum(len(m["content"]) for m in messages) / 3.0
    available_input = max(0, int(options.get("num_ctx", 4096)) - int(options.get("num_predict", 2200)))
    if estimated_input > available_input * 0.8:
        context_warnings.append("The proposal context may be too large for the configured window; information may be truncated. Review the full Stage A evidence or use a larger context.")
    for warning in context_warnings:
        print(f"[Context warning] {warning}", flush=True)
    for attempt in range(2):
        payload = {
            "model": model, "messages": messages, "format": SEED_SCHEMA,
            "stream": False, "think": "low" if "gpt-oss" in model.lower() else False, "options": options,
        }
        try:
            response = ollama_request(port, "chat", payload)
        except OSError as exc:
            if "cuda" not in str(exc).lower() or options.get("num_gpu") == 0:
                raise
            print("[Ollama] CUDA failed. Retrying this draft on the CPU.", flush=True)
            options["num_gpu"] = 0
            response = ollama_request(port, "chat", payload)
        try:
            content = response["message"]["content"].strip()
            fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, flags=re.DOTALL | re.IGNORECASE)
            design = json.loads(fenced[1] if fenced else content)
            values = [design[field] for field in TEXT_FIELDS]
            buildings = design["buildings"]
            journey = design["journey"]
            if not all(isinstance(value, str) and 0 < len(value.strip()) <= 1400 and
                       not any(symbol in value for symbol in "<>") for value in values):
                raise ValueError("Expected nonempty plain-text fields.")
            if not isinstance(buildings, list) or not buildings:
                raise ValueError("Provide at least one building.")
            for building in buildings:
                if not isinstance(building, dict) or set(building) != {"name", "use", "area_m2", "floors", "archetype", "rooms"}:
                    raise ValueError("Each building must match the building schema.")
                if any(not isinstance(building[k], str) or not building[k].strip() or len(building[k]) > 1400 or
                       any(symbol in building[k] for symbol in "<>") for k in ("name", "use")):
                    raise ValueError("Building names and uses must be nonempty plain text.")
                if any(type(building[k]) is not int or building[k] < 1 for k in ("area_m2", "floors")):
                    raise ValueError("Building area and floors must be positive integers.")
                if building["archetype"] not in SEED_SCHEMA["properties"]["buildings"]["items"]["properties"]["archetype"]["enum"]:
                    raise ValueError("Unsupported building archetype.")
                rooms = building["rooms"]
                if not isinstance(rooms, list) or not rooms or not all(isinstance(room, str) and room.strip() and len(room) <= 1400 and not any(symbol in room for symbol in "<>") for room in rooms):
                    raise ValueError("Each building needs named rooms in plain text.")
            if not isinstance(journey, list) or not 3 <= len(journey) <= 7:
                raise ValueError("Expected 3 to 7 journey moments.")
            if not all(isinstance(item, dict) and set(item) == {"theme", "moment", "detail"} and
                       item["theme"] in JOURNEY_THEMES and
                       all(isinstance(item[k], str) and 0 < len(item[k].strip()) <= 1400 and
                           not any(symbol in item[k] for symbol in "<>") for k in ("moment", "detail"))
                       for item in journey):
                raise ValueError("Each journey moment needs a valid theme and nonempty plain-text moment and detail.")
            if not REQUIRED_JOURNEY_THEMES.issubset({item["theme"] for item in journey}):
                raise ValueError("Journey must cover arrival, core nature encounter, and atmosphere/architectural identity.")
            actual_prompt = response.get("prompt_eval_count")
            if isinstance(actual_prompt, int) and available_input and actual_prompt >= available_input * 0.9:
                warning = "The actual input token count approaches the available context budget; check for truncation and consider a larger context."
                if warning not in context_warnings:
                    context_warnings.append(warning)
                    print(f"[Context warning] {warning}", flush=True)
            for warning in quantitative_claim_warnings(design):
                context_warnings.append(warning)
                print(f"[Evidence warning] {warning}", flush=True)
            design["_context_warnings"] = context_warnings
            return design
        except (AttributeError, KeyError, ValueError, TypeError) as exc:
            details = f"{exc} (Ollama stop: {response.get('done_reason', 'unknown')}, tokens: {response.get('eval_count', 'unknown')})"
            if attempt:
                raise ValueError(f"Ollama returned an invalid design for candidate {candidate['site_rank']}: {details}") from exc
            print(f"[Ollama] Retrying candidate {candidate['site_rank']}: {details}", flush=True)
            messages.append({"role": "user", "content": "Return schema-compliant JSON with 3–7 journey moments covering arrival_threshold, core_nature_encounter, and atmosphere_architectural_identity at least once each."})


def make_seed(rank, candidate, design, option):
    engine = candidate["dominant_engine"].lower()
    lenses = design.get("engine_lenses")
    if not isinstance(lenses, list):
        lenses = []
    lenses = list(dict.fromkeys(x.lower() for x in lenses if isinstance(x, str) and x.lower() in ENGINES))
    rationale = design.get("engine_lens_rationale") or "Engine lens choice is not specified."
    strategy = "Hybrid: " + " + ".join(x.title() for x in lenses) if len(lenses) > 1 else ("Select: " + lenses[0].title() if lenses else "Not specified")
    area_m2 = (candidate.get("boundary") or {}).get("area_m2")
    if not isinstance(area_m2, (int, float)) or isinstance(area_m2, bool) or not math.isfinite(area_m2) or area_m2 <= 0:
        raise ValueError(f"Candidate {candidate.get('site_rank')} is missing a valid boundary area.")
    target_feddans = max(50.0, min(70.0, area_m2 / 4200.83))
    volumes = []
    for building in design["buildings"]:
        rooms = building["rooms"]
        area = building["area_m2"]
        net = round(area * 0.78)
        base, remainder = divmod(net, len(rooms))
        volumes.append({
            "name": building["name"], "use": building["use"],
            "area_m2": area, "floors": building["floors"], "archetype": building["archetype"],
            "shape_reason": design["form"], "bridge_or_pile_allowed": False,
            "interior_zones": [
                *({"name": room, "role": "Program", "area_m2": base + (i < remainder)} for i, room in enumerate(rooms)),
                {"name": "Circulation & Tare", "role": "Circulation", "area_m2": area - net},
            ],
        })
    return {
        "rank": rank, "candidate_rank": candidate["site_rank"], "engine": engine, "engine_lenses": lenses,
        "context_warnings": design.get("_context_warnings") or [],
        "title": design["title"], "subtitle": design["subtitle"], "nature_hero": design["nature_hero"],
        "idiom": option[0], "concept_register": option[1], "primary_material": design["materials"],
        "program_anchor": design["program"], "target_feddans": target_feddans, "site_bearing_deg": 0,
        "strategy": strategy, "is_water": False, "tier": "Concept stage",
        "precedent": "Confirm a regional construction precedent with local practitioners during verification.",
        "thesis_summary": {"hook": design["daily_use"], "why_here": design["why_here"],
                           "key_program": design["program"], "gesture_line": design["form"]},
        "thesis_detailed": " ".join(design[key] for key in ("why_here", "daily_use", "form", "materials", "ecological_limits", "monitoring")),
        "engine_trace": {"baseline_proposal": design["program"], "synthesis_note": rationale, "drivers": {engine: design["why_here"]}},
        "engine_reasoning": {"lead": f"{engine.title()} candidate analysis. {design['why_here']}"},
        "nature_to_bldg": design["form"], "bldg_to_nature": design["ecological_limits"],
        "experience_arc": {"core_idea": design["daily_use"], "journey": design["journey"]},
        "activities": [design["program"], design["daily_use"], design["monitoring"]],
        "landscape_summary": {"backbone": design["ecological_limits"], "arch_interface": design["form"], "tradeoffs_risk": design["monitoring"]},
        "volumes": volumes, "orientation": "Set after a field check of access, shade and dry ground.",
        "shape_logic": design["form"], "hypotheses": [design["revenue_hypothesis"], design["monitoring"]],
        "financials": {"building_capex_usd_per_m2": 1050, "landscape_capex_usd_per_m2": 12,
                       "annual_rev_m_usd": 0.7, "opex_ratio": 0.62,
                       "pilot": "Trial a small programme on an existing serviced site.",
                       "scenarios": "Illustrative screening assumptions only. No validated cost, revenue or return.",
                       "funding_partners": ["Potential local operator, unconfirmed"]},
    }


def create_model_seeds(run_dir, title, brief, model, port, gpu_layers):
    summary_path = run_dir / "intermediates/stage_a_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    candidates = choose_candidates(summary)
    if model not in list_models(port):
        raise ValueError(f"Ollama does not list the model {model!r}. Install it locally or choose an available model.")
    target = run_dir / "intermediates/seeds"
    if target.exists():
        raise ValueError(f"Seed directory already exists at {target}. Move it aside before regenerating.")
    options = {"temperature": 0.3, "num_predict": 2200, "num_ctx": 4096}
    if gpu_layers is not None:
        options["num_gpu"] = gpu_layers
    with TemporaryDirectory(prefix="nest-drafts-", dir=target.parent) as work:
        drafts = Path(work) / "seeds"
        drafts.mkdir()
        for rank, (candidate, option) in enumerate(zip(candidates, DESIGN_OPTIONS), 1):
            print(f"[Ollama] {model}: drafting project {rank}/{len(candidates)} for candidate {candidate['site_rank']}", flush=True)
            design = model_design(candidate, title, brief, option, model, port, options,
                                  plot_telemetry=summary.get("observed_plot_telemetry"))
            (drafts / f"site_{rank}_seed.json").write_text(
                json.dumps(make_seed(rank, candidate, design, option), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        drafts.rename(target)


def run_workflow(args):
    plot = plot_id(args.plot_id)
    title = args.title or plot
    data = ROOT / "GIS_Data" / plot
    output = ROOT / "Outputs" / plot
    output.mkdir(parents=True, exist_ok=True)
    temp = ROOT / "Outputs" / "_runtime_temp"
    temp.mkdir(exist_ok=True)
    env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1",
               TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp),
               MPLCONFIGDIR=str(ROOT / "Outputs" / ".matplotlib"))
    national = args.portable_root.resolve()

    def execute(command, **kwargs):
        subprocess.run(command, cwd=ROOT, env=env, check=True, **kwargs)

    lock = output / ".workflow.lock"
    try:
        with lock.open("x", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
    except FileExistsError:
        raise ValueError(f"{plot} already has a run lock. Clear the lock only after confirming the earlier run has stopped.") from None
    try:
        rasters = ["WorldCover_2021_10m.tif", "Copernicus_DSM_native.tif"]
        if not (data / "dataset-inventory.json").is_file() or not all((data / "rasters" / p).is_file() for p in rasters):
            qgis = national / "runtime/qgis/bin/python-qgis-ltr.bat"
            if not qgis.is_file():
                raise FileNotFoundError(f"QGIS Python launcher not found: {qgis}")
            print(f"[GIS] Exporting {plot} from {national}", flush=True)
            execute([str(qgis), "export_nest_plot.py", plot, str(data), "--portable-root", str(national)])
        elif not (data / "data_extent.geojson").is_file():
            print("[GIS warning] This existing plot export predates the 500 m margin. It is being reused without a verified margin; export to a new folder and run a fresh analysis to include it.", flush=True)
        pipeline = [
            sys.executable, "run_nest_pipeline.py", "--data-dir", str(data),
            "--out-dir", str(output), "--plot-title", title, "--no-rag", "--skip-render-pack", "--local-dem-only",
        ]
        stage_a = output / "intermediates/stage_a_summary.json"
        if args.phase in ("all", "a") and (args.phase == "a" or not stage_a.is_file()):
            execute([*pipeline, "--stage-a-only"])
        if args.phase == "a":
            return
        if not stage_a.is_file():
            raise FileNotFoundError("Stage A is missing. Run Stage A or choose A → B → C.")
        seeds = output / "intermediates/seeds"
        if not any(seeds.glob("site_*_seed.json")):
            model = args.model
            if not model:
                models = list_models(args.ollama_port)
                if len(models) != 1:
                    raise ValueError("Choose an Ollama model; automatic selection requires exactly one installed model.")
                model = models[0]
            create_model_seeds(output, title, args.brief, model, args.ollama_port, args.ollama_gpu_layers)
        else:
            print("[Seeds] Reusing existing seeds in this plot's output folder.", flush=True)
        execute([*pipeline, "--skip-stage-a"])
        if not (output / "nest_dashboard.html").is_file():
            raise RuntimeError("The pipeline exited without writing the Story Mode dashboard.")
        return output / "nest_dashboard.html"
    finally:
        lock.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plot_id")
    parser.add_argument("--title")
    parser.add_argument("--phase", choices=("a", "bc", "all"), default="all")
    parser.add_argument("--model", help="Exact name from ollama list")
    parser.add_argument("--ollama-port", type=int, default=11434)
    parser.add_argument("--ollama-gpu-layers", type=int, help="Set the Ollama GPU layer count (0 for CPU)")
    parser.add_argument("--portable-root", type=Path, default=PORTABLE_ROOT)
    parser.add_argument("--brief")
    args = parser.parse_args()
    if args.ollama_gpu_layers is not None and args.ollama_gpu_layers < 0:
        parser.error("--ollama-gpu-layers must be zero or greater.")
    try:
        result = run_workflow(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"NEST workflow: {exc}\n")
    if result:
        print(f"[Story Mode] {result}")


if __name__ == "__main__":
    main()
