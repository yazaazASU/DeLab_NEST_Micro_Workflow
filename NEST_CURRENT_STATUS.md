# NEST current status and open issues

## Current workflow

- Stage A runs Crystals, Cells and Corals spatial analysis and records six force scores per candidate.
- A proposal may draw on one engine lens, several lenses, or leave the lens choice unspecified. Nearby peaks and scores are analytical evidence; they do not require or prohibit a hybrid.
- New local proposal seeds are drafted with Ollama. Its focused prompt includes candidate force and engine scores, mapped feature pointers, scoring drivers, site area, access and warning flags, selected terrain/climate and other plot telemetry with its provenance, the lead engine's principle, and experience and landscape guidance. It does not send full GIS geometry, all telemetry or complete NEST documents: the full evidence remains in Stage A outputs for review. Missing evidence, pending terrain data, possible context-budget pressure, and numerical claims in key narrative fields produce non-blocking warnings for review; these are not complete fact checks. Character-based budget checks are estimates and cannot guarantee that all input fits. The default context remains 4,096 tokens.
- Existing seeds are reused. The proposal-writing path permits a project-specific number of buildings and rooms and 3–7 journey moments covering the three mandatory experience themes.
- Stage B carries the selected candidate's actual force scores to the dashboard. Scores are spatial signals, not proof of resource use or design performance.
- Stage C runs on demand for selected projects. The retired template-based generator is documented in `archive/RETIRED_PROPOSAL_GENERATOR.md`.
- New Ollama seeds derive their site-area target from the candidate area, limited to 50–70 feddans. A target is not proof that a resized boundary respects site constraints.

## Context-window experiment

On one NEST--21-564 candidate, the same local gpt-oss:20b-q4ks model was tested on CPU. The 4K test received a compact site brief and selected NEST principles (907 input tokens) and returned a valid response in about 171 seconds. A 16K test received the full site brief, engine charter and experience-design document (about 10,100 input tokens). Its first response failed validation; a successful retry brought total time to about 926 seconds. Both included unsupported numerical environmental limits. The 16K response was more detailed, but these single runs do not establish that more context improves reliability or that this focused production prompt has been benchmarked.

## Open issues

1. Financial estimates are illustrative and feasibility is not yet established. IRR and ROI are not calculated without a supported cash-flow model; evidence collection and an evidence-based feasibility decision remain to be implemented.
2. Site-boundary scaling toward 50–70 feddans does not by itself prove compliance with ownership, roads, ecology, or physical constraints; constrained smaller sites need an explicit policy.
3. The Ollama path still assigns massing and material directions. Room areas are formula-based starting estimates, not validated designs.
4. Geometry checks exempt bridges and pile-supported footprints from a Preserve-zone overlap test, while the written workflow says zero encroachment. The intended exception needs a decision.
5. Some specifications prescribe large projects and may conflict with a site's capacity or a smaller appropriate intervention.
6. The newer cross-project room-program uniqueness gate can reject separately drafted projects. Its thresholds and interaction with project-specific needs require review.
7. A static dashboard does not initiate Stage C itself; users run the command for selected projects and rebuild the dashboard.
8. Journey validation checks structure, not whether labels and descriptions are semantically reversed. Model-generated numbers and claims still need evidence review.
9. Model context, response sizes, GPU fallback, runtime and factual reliability vary with local hardware and selected model. The recent full-document run was slow and needed a retry; use focused evidence and measure token counts before increasing context.

New plot exports request GIS data for a 500 m margin around the original 5 × 5 km plot. Candidate centres and engine grid scores remain inside that plot; the margin supplies additional context for candidate boundaries. Candidates and resized projects extending beyond the 500 m margin are rejected; crossing the original plot alone is allowed and flagged. Older exports without a recorded extent use a reconstructed nominal margin for the boundary check, which does not mean data exists there. The outside area is not scored as a neighboring plot, and the requested extent does not prove every GIS dataset covers it; inspect the dataset inventory. Older cached exports do not gain the margin automatically and must be exported and analyzed afresh.
