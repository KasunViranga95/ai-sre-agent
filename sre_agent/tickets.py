"""ITIL-style numbers, priority and state for each incident. They exist with or without ServiceNow.

alert (ALT)    the detection
incident (INC) the interruption, closed when service is back
problem (PRB)  the root cause; repeated incidents of the same kind share one
"""
from __future__ import annotations

HIGH, MEDIUM, LOW = 1, 2, 3
WORD = {1: "High", 2: "Medium", 3: "Low"}
PRIORITY = {1: "1 - Critical", 2: "2 - High", 3: "3 - Moderate", 4: "4 - Low", 5: "5 - Planning"}
OFFLINE = ("app_stopped", "app_unhealthy", "bad_release")
RATING = {"database_down": (HIGH, HIGH), "database_unclear": (MEDIUM, HIGH), "disk_filling": (MEDIUM, HIGH)}
CATEGORY = {"database_down": "Database", "database_unclear": "Database", "backup_missing": "Database",
            "disk_filling": "Hardware", "memory_low": "Hardware", "cannot_tell": "Software"}


def rating(kind, env) -> tuple[int, int]:
    """(impact, urgency)"""
    if kind in RATING:
        return RATING[kind]
    if env == "dev":
        return LOW, MEDIUM
    if kind in OFFLINE:
        return HIGH, HIGH
    return MEDIUM, HIGH if env == "prod" else MEDIUM


def describe(incident: dict, phase: str) -> dict:
    rule = incident["rule"]
    manual = (incident.get("facts") or {}).get("manual")          # what a person chose
    impact, urgency = (manual["impact"], manual["urgency"]) if manual else rating(rule["kind"], rule["env"])
    resolved = bool(incident["resolved"])
    seen = any(e["kind"] == "acknowledged" for e in incident.get("events", []))
    return {
        "alert": "" if manual else f"ALT{incident['id']:07d}", "alert_state": "Cleared" if resolved else "Acknowledged" if seen else "Active",
        "incident": f"INC{incident['id']:07d}", "problem": f"PRB{incident.get('problem_id', incident['id']):07d}",
        "impact": WORD[impact], "urgency": WORD[urgency], "priority": PRIORITY[impact + urgency - 1],
        "state": "Resolved" if resolved else "New" if phase == "open" and not seen else "In Progress",
        "problem_state": "Corrective actions open" if resolved else "Root cause analysis",
        "category": manual["category"] if manual else CATEGORY.get(rule["kind"], "Software"),
        "service": {"prod": "Mini ERP (production)", "dev": "Mini ERP (dev)"}.get(rule["env"], "Mini ERP platform"),
        "occurrences": incident.get("occurrences", 1),
    }
