# NEST + 3 Engines

For the current implementation, recent context tests and known limitations, see [NEST current status and open issues](NEST_CURRENT_STATUS.md).

For a standalone classroom illustration, open [the IRR teaching example](financial_irr_demo.html). It uses invented figures and is not a project forecast or a feasibility assessment.

**NEST** is an autonomous, Experience-First spatial evaluation and architectural synthesis system for Egyptian 5×5 km GIS plots. It coordinates **3 spatial lenses**—**Crystals** (Development), **Cells** (Adaptation), and **Corals** (Coordination)—across 6 Nature-First Spatial Forces to synthesize distributed, nature-celebrating project constellations (`50–70 feddans`).

---

## Prerequisites & Input Plot Format

- **Runtime:** Python 3.10+ (`pip install -r requirements.txt`) and **Node.js** (`node --check` validates generated dashboard JS).
- **Input GIS Plot Folder:** Expects `<PLOT>.gpkg`, `boundary.geojson`, `Layer export inventory.csv`, and `rasters/L###_*.tif` (10 m ESA WorldCover, 10 m GHSL Built, Copernicus DEM).

---

## 3-Phase Agent Workflow

### Phase 1 — Spatial Evaluation & Site Context (Stage A)
Run Stage A on a GIS plot folder. It fuses 10 m built-up rasters and OSM/GIS layers and writes `intermediates/agent_site_context.md`:

```bash
python run_nest_pipeline.py --data-dir "<PLOT_DIR>" --out-dir "Outputs/<PLOT_NAME>" --plot-title "<PLOT_NAME>" --stage-a-only
```

### Phase 2 — Agent Seed Authoring & Full Build (Stage B → Dashboard → Render Pack)
With Ollama running, the pipeline drafts new proposal seeds using the local model and then executes **Stage B → DEM Gate → Pre-Render Gate → `nest_dashboard.html` → `renders/render_pack/`**. Existing seeds are reused. Provide `--model` when more than one model is installed; a single installed model is selected automatically. Agent-authored seed files can also be supplied.

```bash
python run_nest_pipeline.py --data-dir "<PLOT_DIR>" --out-dir "Outputs/<PLOT_NAME>" --plot-title "<PLOT_NAME>" --skip-stage-a --model "<OLLAMA_MODEL>"
```

### Phase 3 — Visual Render Pack & Moment Storyboard
Follow `Outputs/<PLOT_NAME>/renders/README.md` and `renders/render_pack/render_jobs.json` (`aerial`, `hero`, and `moment_1..N` jobs grouped by `chat_group`), then rebuild the dashboard so saved renders appear in `nest_dashboard.html`:

```bash
python build_nest_dashboard.py --run-dir "Outputs/<PLOT_NAME>" --plot-title "<PLOT_NAME>"
```

---

## Repository Structure

- `run_nest_pipeline.py` — End-to-end orchestrator (`Stage A → RAG Context Brief → Agent Seed Gate → Stage B → DEM Gate → Pre-Render Gate → Dashboard → Render Pack`). Pass `--no-rag` to disable RAG retrieval.
- `nest_rag_client.py` & `NEST-Portable-RAG-v3/` — Dual-channel multilingual (EN + AR) E5 vector search over 145 architectural books and Egyptian building codes (`codes/*` + `ref/*`), automatically enriching `agent_site_context.md`, `stage_b_projects.json`, `NEST_Executive_Report.md`, and `nest_dashboard.html`.
- `run_3_engines.py` & `heatmap_engine.py` — Stage A `.gpkg` + 10 m raster built-up fusion, 50 m × 50 m force scoring, and `stage_a_summary.json`.
- `dashboard_3engines_view.py` — Synchronized 4-panel **3-Engine Analysis Maps** view (*Crystals, Cells, Corals, Combined Result*).
- `terrain_intelligence.py` & `raster_ground_truth.py` — Copernicus DEM relief gate & 10 m WorldCover/GHSL raster ground-truth reader.
- `stage_b_builder.py` — Expands agent-authored Stage B seeds into reconciled `stage_b_projects.json` and `NEST_Executive_Report.md`.
- The former rule-based proposal generator is retired; its history and reasons are documented in [`archive/RETIRED_PROPOSAL_GENERATOR.md`](archive/RETIRED_PROPOSAL_GENERATOR.md).
- `build_nest_dashboard.py` — Generates the interactive **NEST Story Mode** dashboard (`nest_dashboard.html`) with the **Guest Journey Storyboard**.
- `GENERAL_KNOWLEDGE/` — Governing specs ([`WORKFLOW.md`](GENERAL_KNOWLEDGE/WORKFLOW.md), [`nest_workflow.md`](GENERAL_KNOWLEDGE/nest_workflow.md), [`NEST_Experience_Design.md`](GENERAL_KNOWLEDGE/NEST_Experience_Design.md), [`STAGE_B_QUICKREF.md`](GENERAL_KNOWLEDGE/STAGE_B_QUICKREF.md), [`architectural_render_skill/`](GENERAL_KNOWLEDGE/architectural_render_skill/SKILL.md)).
- `EGYPT_KNOWLEDGE/` — Regional architectural, climate, and material briefs across Egypt.
- `UI Handover/` — Brand design tokens, fonts, and official NEST + DeLab logos.
## Run by NEST plot ID on Windows

Start your local Ollama app, then launch the workflow controls from the repository folder:

```powershell
.\.venv\Scripts\python.exe .\nest_workflow_server.py
```

Open [NEST Workflow](http://127.0.0.1:8876/), enter a plot ID from the NEST Egypt grid, and select an installed Ollama model. **A → B** exports the plot GIS when necessary, runs the spatial engines, drafts design seeds with Ollama, and runs the existing Stage B pipeline. Stage C is generated on demand for selected projects. An existing Stage A result and existing seeds are reused. Use **Stage A only** to refresh the spatial analysis, or **Stage B** to continue from Stage A. The interface links to each plot's output. Python performs the spatial and geometry calculations. Ollama drafts conceptual proposals from the Stage A evidence.

The runner defaults to `G:\Nest\NEST 2.2 Portable`. To use a different portable GIS installation, start the server or workflow with `--portable-root 'X:\path\to\NEST 2.2 Portable'`.

To run one plot from a terminal, including Antigravity's terminal:

```powershell
.\.venv\Scripts\python.exe .\nest_workflow.py NEST--21-564 --model 'gpt-oss:20b-q4ks' --title 'Mut, 3 km north'
```

To run the two shortlisted plots after Siwa, open this repository in Antigravity and have it execute the following command locally. The batch processes Mut and Deir Mawas and reports which plot failed if either command exits with an error.

```powershell
.\run_other_plots.cmd 'gpt-oss:20b-q4ks'
```

## Generate project skills on demand

Select a project rank from the dashboard, then run `python stage_c_skills.py --run-dir "Outputs/<PLOT_NAME>" --sites 1 --count 7` and rebuild the dashboard with `python build_nest_dashboard.py --run-dir "Outputs/<PLOT_NAME>"`. The count may be 6–9 and defaults to 9; all three engines contribute. Selected lenses are prioritized without requiring a particular combination. Use `--all` only when skills are explicitly wanted for every project.
