# Retired rule-based proposal generator

The former `synthesize_seeds_from_stage_a` generator is disconnected. Its legacy entry point raises an error rather than generating proposals. The normal pipeline uses Ollama to draft new seeds or accepts separately authored seeds.

The generator selected names, activities and project types from fixed templates. More seriously, it mapped the Stage A `Corridor & Network Connectivity` score to a `Food` theme and `Heritage & Culture Gravity` to an `Air` theme. Those force scores do not establish food potential or wind conditions. The generator also selected the first five candidates rather than considering the full portfolio; the tested output included unsupported site claims and oversized programs.

The original function is retained as non-executable historical reference in `retired_rule_based_generator.py.txt`. Related template constants remain in `stage_b_builder.py` as historical data but are not called by the active seed-expansion path. Do not use them to infer site evidence. If a new generator is developed, it should explicitly distinguish measured evidence, design hypotheses, and unverified assumptions.
