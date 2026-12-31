"""The sector list in ``config/sectors.yaml``. Adding a sector there needs no code."""

from __future__ import annotations

from functools import lru_cache

import yaml
from sqlalchemy.orm import Session

from ..settings import get_settings

ENOUGH = 2  # with fewer companies that have the main figure, a sector has nothing to compare


@lru_cache(maxsize=1)
def config() -> dict:
    return yaml.safe_load((get_settings().config_dir / "sectors.yaml").read_text(encoding="utf-8"))


def groups_of(item: dict) -> list[str]:
    """Industry codes shown for one sector, in display order."""
    detailed = item.get("groups", [])
    return [*detailed, item["code"]] if item.get("detailed_first") else [item["code"], *detailed]


def sector_of(code: str) -> dict | None:
    """The sector that an industry code belongs to."""
    return next((s for s in config()["sectors"] if code in groups_of(s)), None)


def family(code: str) -> str:
    """The prefix under which loose company names such as "Vi" are safe for this code."""
    item = sector_of(code)
    if code.startswith("sector.") and item:
        return item["groups"][0].split(".")[0] if item.get("groups") else code
    return code.split(".")[0]


def _with_headline(session: Session, code: str) -> int:
    from ..metrics.registry import get_registry
    from ..metrics.series import points
    from .service import node, participants

    profile = get_registry().profile(node(session, code).profile)
    return len(points(session, profile.headline, [p.entity.id for p in participants(session, code)]))


def overview(session: Session) -> list[dict]:
    """Every sector with its groups and how much is known about each."""
    from ..metrics.registry import get_registry
    from ..metrics.series import points
    from .overview import tree
    from .service import node, participants

    nodes = {n["code"]: n for n in tree(session)}
    out = []
    for item in config()["sectors"]:
        members = participants(session, item["code"])
        profile = get_registry().profile(node(session, item["code"]).profile)
        figures = points(session, profile.headline, [p.entity.id for p in members])
        groups = [c for c in groups_of(item) if c in nodes]
        # The best group decides: ports have figures of their own even where the whole sector has few.
        comparable = max([len(figures), *(_with_headline(session, c) for c in groups if c != item["code"])])
        out.append(
            {
                "name": item["name"],
                "code": item["code"],
                "companies": len(members),
                "verified": sum(p.status == "verified" for p in members),
                "headline": profile.metrics[profile.headline].label,
                "with_headline_figure": len(figures),
                "comparable": comparable,
                "limited": comparable < ENOUGH,
                "groups": [
                    {"code": c, "name": nodes[c]["name"], "participants": nodes[c]["participants"]} for c in groups
                ],
            }
        )
    return out
