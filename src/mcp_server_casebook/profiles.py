"""Ontology profiles. Each profile fixes the case kinds and the entity vocabulary used by the graph projection."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    name: str
    description: str
    domain_suffix: str  # default Graphiti group_id is "<org>-<suffix>"
    kinds: tuple[str, ...]
    entity_types: tuple[str, ...]


PROFILES: dict[str, Profile] = {
    p.name: p
    for p in (
        Profile(
            "isp-helpdesk",
            "ISP helpdesk: service outages, connection point diagnostics",
            "helpdesk",
            ("incident", "request"),
            ("Customer", "ConnectionPoint", "Device", "Site", "Service", "Symptom", "Cause", "Remedy"),
        ),
        Profile(
            "eshop-sales",
            "Online shop: orders and complaints",
            "sales",
            ("order", "complaint"),
            ("Customer", "Order", "Product", "Batch", "Carrier", "Complaint", "Defect", "Remedy"),
        ),
        Profile(
            "ci-build",
            "Continuous integration: failed builds and their fixes",
            "builds",
            ("build-failure",),
            ("Package", "Repository", "JenkinsJob", "Distro", "BuildNode", "ErrorSignature", "Cause", "Fix", "Rule"),
        ),
        Profile(
            "dev-support",
            "Development support: tickets and customer requests",
            "redmine",
            ("ticket",),
            ("Project", "Client", "Ticket", "Component", "Symptom", "Cause", "Fix"),
        ),
    )
}
