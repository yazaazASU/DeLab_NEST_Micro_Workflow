"""Display safeguards for illustrative and legacy NEST financial data."""

from copy import deepcopy

REQUIRED_FINANCIAL_EVIDENCE = [
    "Land, construction, infrastructure and landscape costs with sources and timing",
    "Demand, prices, occupancy and revenue assumptions supported by market evidence",
    "Annual operating, maintenance, staffing and replacement costs",
    "Project life, construction schedule and annual cash-flow timing",
    "Taxes, inflation, working capital and any terminal or residual value",
    "Discount rate and, if assessing equity returns, financing terms and debt payments",
    "Ownership, permitting, funding and risk assumptions with sources",
]


def safe_financial_projects(projects):
    """Never re-display the retired formula as IRR when opening older results."""
    result = deepcopy(projects)
    for project in result:
        fin = project.setdefault("fin", {})
        if not fin.get("financial_method"):
            fin.update({"irr": "Not calculated", "roi": "Not calculated",
                        "payback": "Not estimated", "scenarios": "Not calculated; rebuild from verified assumptions.",
                        "financial_method": "Legacy values require recalculation from documented assumptions."})
        fin["feasibility_status"] = "Not yet established"
        fin["estimate_status"] = "Illustrative estimates; inputs and assumptions are unverified"
    return result
