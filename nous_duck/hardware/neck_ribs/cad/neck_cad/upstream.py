"""唯讀讀取上游 STL。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import trimesh

from .geom import from_trimesh

REPO = Path(__file__).resolve().parents[5]


@lru_cache(maxsize=None)
def load(name: str):
    return from_trimesh(trimesh.load(REPO / "print" / f"{name}.stl", force="mesh"))
