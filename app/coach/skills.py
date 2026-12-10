"""The ADHD skills library: markdown files in /skills with a small front matter.

Each file starts with:
---
name: task-initiation
summary: One line on when to use it.
---
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache

from app.config import config

_FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)


@dataclass(frozen=True)
class Skill:
    name: str
    summary: str
    body: str


def _parse(text: str, fallback_name: str) -> Skill:
    meta: dict[str, str] = {}
    body = text
    match = _FRONT.match(text)
    if match:
        for line in match.group(1).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                meta[key.strip()] = value.strip()
        body = text[match.end():]
    return Skill(name=meta.get("name", fallback_name), summary=meta.get("summary", ""), body=body.strip())


@lru_cache(maxsize=1)
def load_skills(skills_dir: str | None = None) -> dict[str, Skill]:
    directory = skills_dir or config.skills_dir
    skills: dict[str, Skill] = {}
    if not os.path.isdir(directory):
        return skills
    for filename in sorted(os.listdir(directory)):
        if not filename.endswith(".md"):
            continue
        with open(os.path.join(directory, filename), encoding="utf-8") as handle:
            skill = _parse(handle.read(), filename[:-3])
        skills[skill.name] = skill
    return skills


def skills_index() -> str:
    skills = load_skills()
    if not skills:
        return "(no skills installed)"
    return "\n".join(f"- {s.name}: {s.summary}" for s in skills.values())


def read_skill(name: str) -> str:
    skills = load_skills()
    key = name.strip().lower().removesuffix(".md")
    skill = skills.get(key)
    if skill is None:
        raise KeyError(f"No skill named '{name}'. Available: {', '.join(skills)}")
    return skill.body
