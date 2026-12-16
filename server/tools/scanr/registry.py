"""Canonical scanR index names and descriptions."""

import os
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class IndexSpec:
    description: str


IndexName = Literal[
    "scanr-publications",
    "scanr-persons",
    "scanr-organizations",
    "scanr-projects",
    "scanr-participations",
    "scanr-patents",
]

INDEXES: dict[IndexName, IndexSpec] = {
    "scanr-publications": IndexSpec(
        "Scientific publications and other research outputs.",
    ),
    "scanr-persons": IndexSpec(
        "Researchers and other people in the research ecosystem.",
    ),
    "scanr-organizations": IndexSpec(
        "Research organizations and institutions.",
    ),
    "scanr-projects": IndexSpec(
        "Research project records. Choose this index when asking about the project itself, such as its title, description, dates, or identifiers.",
    ),
    "scanr-participations": IndexSpec(
        "Relationships recording a person's or organization's participation in a research project. Choose this index to find who participated in a project, which projects an entity participated in, or participation-specific details.",
    ),
    "scanr-patents": IndexSpec(
        "Patents and patent-related research outputs.",
    ),
}


def schema_url(name: IndexName) -> str:
    return f"{os.getenv('SCANR_SCHEMAS_URL')}/{name}.yaml"
