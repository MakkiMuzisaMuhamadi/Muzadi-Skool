"""
Standard Ugandan classes.

    PLE  (primary)            P.1 -> P.2 -> ... -> P.7   (P.7 leaves: Terminal)
    UCE  (O level)            S.1 -> S.2 -> S.3 -> S.4   (S.4 finishes O level: Cycle exit,
                                                          learners are readmitted to S.5)
    UACE (A level)            S.5 -> S.6                 (S.6 leaves: Terminal)

ensure_standard_classes(school) creates the classes a school is missing for the
levels it runs and links each class to the next one for promotion. It never
changes or deletes a class the school already has, so it is safe to run again
(after a level is added, or on an old school). Streams are left to the school.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.db import transaction

from mainApp.models.models import Class

# level code -> [(name, short_name), ...] in promotion order.
STANDARD_CLASSES = {
    "PLE": [(f"P.{n}", f"P{n}") for n in range(1, 8)],
    "UCE": [(f"S.{n}", f"S{n}") for n in range(1, 5)],
    "UACE": [(f"S.{n}", f"S{n}") for n in range(5, 7)],
}

# What happens after the last class of each level.
LAST_CLASS_MODE = {"PLE": "TERMINAL", "UCE": "CYCLE_EXIT", "UACE": "TERMINAL"}

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}


def class_key(name: str):
    """
    'P.1', 'P1', 'p 1', 'Primary One', 'Primary 1' -> ('P', 1);  'S.4', 'Senior Four' -> ('S', 4).
    None when the name is not a standard class (e.g. 'Baby Class', 'S.4 Arts Repeaters').
    """
    text = re.sub(r"[\s._-]+", " ", (name or "").strip().lower())
    m = re.fullmatch(r"(p|s|primary|senior)\s*(\d|one|two|three|four|five|six|seven)", text)
    if not m:
        return None
    letter = m.group(1)[0].upper()
    num = m.group(2)
    num = int(num) if num.isdigit() else _WORDS[num]
    return letter, num


@dataclass
class StandardClassesResult:
    created: list = field(default_factory=list)
    existing: list = field(default_factory=list)
    linked: list = field(default_factory=list)        # classes whose next class / exit was set


def missing_standard_classes(school):
    """[(level, name), ...] standard classes the school does not have yet."""
    have = {}
    for c in Class._base_manager.filter(school=school).only("name", "short_name", "level_id"):
        for key in (class_key(c.name), class_key(c.short_name)):
            if key:
                have.setdefault(c.level_id, set()).add(key)
    missing = []
    for level in school.level.all().order_by("order", "name"):
        for name, _short in STANDARD_CLASSES.get((level.code or "").upper(), []):
            if class_key(name) not in have.get(level.id, set()):
                missing.append((level, name))
    return missing


@transaction.atomic
def ensure_standard_classes(school, levels=None, link=True) -> StandardClassesResult:
    """
    Create the missing standard classes for the school's levels (or only ``levels``)
    and, with ``link``, set promotion (next class / exit) on standard classes that
    have none yet. Existing classes keep their names and settings.
    """
    result = StandardClassesResult()
    wanted = {getattr(lv, "code", lv).upper() for lv in levels} if levels else None

    for level in school.level.all().order_by("order", "name"):
        code = (level.code or "").upper()
        plan = STANDARD_CLASSES.get(code)
        if not plan or (wanted and code not in wanted):
            continue

        existing = {}
        for c in Class._base_manager.filter(school=school, level=level).order_by("id"):
            key = class_key(c.name) or class_key(c.short_name)
            if key and key not in existing:
                existing[key] = c

        chain = []
        for name, short in plan:
            key = class_key(name)
            klass = existing.get(key)
            if klass is None:
                klass = Class.objects.create(school=school, level=level, name=name, short_name=short)
                result.created.append(klass)
            else:
                result.existing.append(klass)
            chain.append(klass)

        if not link:
            continue
        for i, klass in enumerate(chain):
            is_last = i == len(chain) - 1
            # Only fill in what is not set yet: never undo the school's own choices.
            if klass.next_class_id or klass.progression_mode != "NORMAL":
                continue
            if is_last:
                klass.progression_mode = LAST_CLASS_MODE.get(code, "TERMINAL")
                klass.save(update_fields=["progression_mode"])
            else:
                klass.next_class = chain[i + 1]
                klass.save(update_fields=["next_class"])
            result.linked.append(klass)
    return result
