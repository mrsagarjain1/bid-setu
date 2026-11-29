"""Deterministic road-construction classifier and LangChain text builder."""

from __future__ import annotations

import re
from dataclasses import dataclass

from pnc_bidding.domain.models import IST, TenderDocument

SUBCATEGORY_CATALOG: dict[str, dict[str, object]] = {
    "highway-construction": {
        "label": "Highway & Expressway Construction",
        "patterns": [
            r"\bnational\s+highways?\b",
            r"\bnh[-\s]?\d+[a-z]?\b",
            r"\bexpressways?\b",
            r"\bfrontier\s+highway\b",
            r"\b\d+[-\s]?lane\s+(?:highway|corridor|bypass|ring\s+road)\b",
            r"\bhighways?\b",
            r"\bbypass(?:es)?\b",
            r"\bring\s+roads?\b",
        ],
    },
    "road-construction": {
        "label": "New Road Construction",
        "patterns": [
            r"\bconstruction\s+of\s+(?:[\w\s,-]{0,40})?roads?\b",
            r"\bnew\s+roads?\b",
            r"\broad\s+construction\b",
            r"\bapproach\s+roads?\b",
            r"\binternal\s+roads?\b",
            r"\baccess\s+roads?\b",
            r"\blink\s+roads?\b",
            r"\bservice\s+roads?\b",
        ],
    },
    "widening-upgradation": {
        "label": "Widening, Strengthening & Upgradation",
        "patterns": [
            r"\bwidening\b",
            r"\bupgradation\b",
            r"\bstrengthening\b",
            r"\bpaved\s+shoulder\b",
            r"\bcarriageway\b",
            r"\bfour[-\s]?laning\b",
            r"\btwo[-\s]?laning\b",
            r"\b2[-\s]?lane\b",
            r"\b4[-\s]?lane\b",
            r"\b6[-\s]?lane\b",
            r"\bimprovement\s+of\s+(?:existing\s+)?(?:[\w\s,-]{0,30})?road\b",
        ],
    },
    "resurfacing-repair": {
        "label": "Resurfacing, Renewal & Repairs",
        "patterns": [
            r"\bresurfacing\b",
            r"\brenewal\b",
            r"\boverlay\b",
            r"\bpothole\b",
            r"\brepair(?:s|ing)?\s+of\s+(?:[\w\s,-]{0,30})?road\b",
            r"\bone\s+time\s+improvement\b",
            r"\brehabilitation\s+and\s+upgradation\b",
            r"\brectification\s+of\s+black\s+spot\b",
            r"\bslope\s+protection\b",
            r"\blandslide\s+mitigation\b",
        ],
    },
    "cc-bituminous-road": {
        "label": "CC & Bituminous / Asphalt Roads",
        "patterns": [
            r"\bcc\s+road\b",
            r"\bcement\s+concrete\s+road\b",
            r"\bbituminous\b",
            r"\basphalt\b",
            r"\bbt\s+road\b",
            r"\bwbm\b",
            r"\bwhite\s+topping\b",
            r"\bpavement\b",
            r"\bhot\s+mix\b",
        ],
    },
    "rural-road": {
        "label": "Rural & PMGSY Roads",
        "patterns": [
            r"\bpmgsy\b",
            r"\brural\s+road\b",
            r"\bgram\s+sadak\b",
            r"\bvillage\s+road\b",
        ],
    },
    "bridges-tunnels": {
        "label": "Bridges, Flyovers & Tunnels",
        "patterns": [
            r"\btunnel(?:s)?\b",
            r"\bmajor\s+bridge\b",
            r"\bminor\s+bridge\b",
            r"\bbridge\b",
            r"\bflyover\b",
            r"\bviaduct\b",
            r"\brob\b",
            r"\brub\b",
            r"\bunderpass\b",
            r"\bculvert\b",
        ],
    },
    "consultancy-supervision": {
        "label": "Authority's Engineer, DPR & Supervision",
        "patterns": [
            r"\bauthority.?s\s+engineer\b",
            r"\bindependent\s+engineer\b",
            r"\bdpr\b",
            r"\bdetailed\s+project\s+report\b",
            r"\bsupervision\s+of\s+construction\b",
            r"\bconsultancy\s+services\b",
        ],
    },
    "road-maintenance": {
        "label": "O&M & Road Maintenance",
        "patterns": [
            r"\bmaintenance\s+of\s+(?:[\w\s,-]{0,40})?(?:road|highway|nh)\b",
            r"\boperation\s+and\s+maintenance\b",
            r"\bo\s*&\s*m\b",
            r"\broutine\s+maintenance\b",
            r"\bperiodic\s+renewal\b",
            r"\btoll\s+plaza\b",
        ],
    },
}

# Explicit non-road administrative/office signals that alone should not count as road construction
_GENERAL_ROAD_SIGNAL = re.compile(
    r"\b(?:roads?|highways?|nh[-\s]?\d+[a-z]?|expressways?|carriageway|pavement|"
    r"bituminous|asphalt|pmgsy|tunnels?|bridges?|flyovers?|viaducts?|"
    r"bypass(?:es)?|culverts?|underpass(?:es)?|toll\s+plaza|paved\s+shoulder|lane)\b",
    re.IGNORECASE,
)

_COMPILED_SUBCATEGORIES: dict[str, list[re.Pattern[str]]] = {
    slug: [re.compile(p, re.IGNORECASE) for p in meta["patterns"]]  # type: ignore[index]
    for slug, meta in SUBCATEGORY_CATALOG.items()
}


@dataclass(frozen=True)
class ClassificationResult:
    is_road_related: bool
    category: str
    subcategories: list[str]
    keywords_matched: list[str]


def get_subcategory_label(slug: str) -> str:
    meta = SUBCATEGORY_CATALOG.get(slug)
    return str(meta["label"]) if meta else slug.replace("-", " ").title()


def classify_tender(title: str, organization: str = "") -> ClassificationResult:
    """Classify a tender deterministically into road construction + subcategories."""
    text = title.strip()
    matched_subcats: list[str] = []
    matched_keywords: set[str] = set()

    for slug, patterns in _COMPILED_SUBCATEGORIES.items():
        subcat_hit = False
        for pattern in patterns:
            m = pattern.search(text)
            if m:
                subcat_hit = True
                matched_keywords.add(re.sub(r"\s+", " ", m.group(0).strip().lower()))
        if subcat_hit:
            matched_subcats.append(slug)

    has_core_road_term = bool(_GENERAL_ROAD_SIGNAL.search(text))

    # Avoid marking generic admin consultancy (e.g. "Consultancy for IT audit") as road-related
    # unless a core road/bridge/tunnel/highway signal is also present.
    non_consultancy_hits = [s for s in matched_subcats if s != "consultancy-supervision"]
    is_road = has_core_road_term or bool(non_consultancy_hits)

    if not is_road:
        matched_subcats = []
        matched_keywords = set()

    return ClassificationResult(
        is_road_related=is_road,
        category="road_construction" if is_road else "other",
        subcategories=matched_subcats,
        keywords_matched=sorted(matched_keywords),
    )


def build_text_for_ai(
    *,
    title: str,
    organization: str,
    source: str,
    portal_tender_id: str | None,
    state: str | None,
    city: str | None,
    category: str,
    subcategories: list[str],
    closing_at_dt=None,
    published_at_dt=None,
    estimated_value_display: str = "Refer Docs",
    documents: list[TenderDocument] | None = None,
) -> str:
    """Build a clean, normalized document string for downstream LangChain / embeddings."""
    location_parts = [p for p in (city, state, "India") if p]
    lines = [
        f"Title: {title}",
        f"Organization: {organization}",
        f"Source Portal: {source.upper()}",
        f"Tender ID: {portal_tender_id or 'Not Assigned'}",
        f"Location: {', '.join(location_parts)}",
        f"Category: {category}",
    ]
    if subcategories:
        labels = [get_subcategory_label(s) for s in subcategories]
        lines.append(f"Subcategories: {', '.join(labels)}")
    lines.append(f"Estimated Value: {estimated_value_display}")
    if published_at_dt is not None:
        lines.append(f"Published: {published_at_dt.astimezone(IST).strftime('%d-%m-%Y %H:%M IST')}")
    if closing_at_dt is not None:
        lines.append(
            f"Bid Due Date: {closing_at_dt.astimezone(IST).strftime('%d-%m-%Y %H:%M IST')}"
        )
    if documents:
        doc_summary = ", ".join(f"{d.label} ({d.kind})" for d in documents)
        lines.append(f"Documents: {doc_summary}")
    return "\n".join(lines)
