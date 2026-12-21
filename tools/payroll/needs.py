"""Write the open Needs Kelly items. Nothing here pays anyone."""

from __future__ import annotations

from datetime import datetime

from .config import AppConfig, data_dir
from .state import Store


def publish(config: AppConfig, store: Store, now: datetime) -> None:
    del config
    path = data_dir() / "NEEDS_KELLY.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Needs Kelly",
        "",
        f"Updated {now.isoformat()}",
        "",
    ]
    items = store.needs()
    if not items:
        lines.append("Nothing is waiting.")
    else:
        for item in items:
            needed = str(item.get("needed") or "").strip()
            if needed:
                lines.append(f"- {needed}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
