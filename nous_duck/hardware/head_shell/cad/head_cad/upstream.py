"""唯讀載入上游列印檔（`print/*.stl`），座標就是上游頭殼的列印座標（mm）。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np
import trimesh
from manifold3d import CrossSection, Manifold

from . import params as P
from .geom import from_trimesh


def default_repo_root() -> Path:
    # .../nous_duck/hardware/head_shell/cad/head_cad/upstream.py → repo 根目錄往上 5 層
    return Path(__file__).resolve().parents[5]


@lru_cache(maxsize=8)
def load(name: str, repo_root: Path | None = None) -> Manifold:
    root = Path(repo_root or default_repo_root())
    return from_trimesh(trimesh.load(root / "print" / f"{name}.stl"))


@lru_cache(maxsize=1)
def sheet_outline() -> CrossSection:
    """底板外輪廓（孔不算）。底板邊緣上下不完全一樣寬，取幾個高度切片的聯集。"""
    out = None
    for z in (P.SHEET_Z0 + 0.05, P.SHEET_Z0 + 0.5, P.SHEET_SLICE_Z, P.SHEET_Z1 - 0.5, P.SHEET_Z1 - 0.05):
        polys = load("head_bot_sheet").slice(z).to_polygons()
        pts = np.asarray(max(polys, key=lambda p: abs(_area(np.asarray(p)))))
        if _area(pts) < 0:
            pts = pts[::-1]
        cs = CrossSection([pts.tolist()])
        out = cs if out is None else out + cs
    # 幾個切片的頂點會差不到 0.01 mm，合併後簡化，避免輸出 STL 有幾乎重合的頂點
    return out.simplify(0.02)


def _area(p: np.ndarray) -> float:
    return 0.5 * float(np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1]))


def sheet_holes(z: float = P.SHEET_SLICE_Z) -> list[tuple[float, float, float]]:
    """底板上的圓孔：(x, y, 直徑)。"""
    out = []
    for p in load("head_bot_sheet").slice(z).to_polygons():
        c = np.asarray(p)
        ctr = c.mean(0)
        r = np.linalg.norm(c - ctr, axis=1)
        if r.max() < 9 and r.std() < 0.35:
            out.append((float(ctr[0]), float(ctr[1]), float(2 * r.mean())))
    return out
