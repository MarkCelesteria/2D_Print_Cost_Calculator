"""Render a snapshot of the ID editor without reading or changing any widgets."""
import gc
import math
from dataclasses import dataclass

import numpy as np
from PIL import Image

from printcost.core import photofx as fx


def cover(source, size):
    w, h = size
    k = max(w / source.width, h / source.height)
    img = source.resize((max(w, round(source.width * k)), max(h, round(source.height * k))), Image.LANCZOS)
    x, y = (img.width - w) // 2, (img.height - h) // 2
    return np.asarray(img.crop((x, y, x + w, y + h)))


@dataclass
class PhotoRender:
    work: np.ndarray
    light: dict
    light_map: np.ndarray
    alpha: object
    edge_map: np.ndarray
    feather: float
    shrink: int
    sharp: int
    bg: str
    bg_image: object
    even: object = None
    protect: object = None
    finished: object = None
    background: object = None
    lit_global: object = None
    lit: object = None

    def _background(self, size):
        if self.bg == "image":
            return cover(self.bg_image, size)
        return fx.hex_to_rgb(self.bg)

    def _even(self):
        if self.light.get("even") and self.even is None:
            self.even = fx.make_even_map(self.work, self.alpha)
        return self.even

    def preview(self, small=None):
        """During slider movement use a reduced image, then settle at full working resolution."""
        quick = small is not None
        src = small if quick else self.work
        h, w = src.shape[:2]
        if quick or self.lit_global is None:
            self.lit_global = fx.apply_lighting(src, self.light, self._even())
            self.lit = fx.apply_local_light(self.lit_global, self.light_map)
        view = self.lit
        if self.alpha is not None:
            if self.protect is None:
                self.protect = fx.interior_mask(self.alpha)
            if self.finished is None:
                alpha, protect, scale = self.alpha, self.protect, 1.0
                if quick:
                    scale = max(h, w) / max(alpha.shape)
                    alpha = np.asarray(Image.fromarray(alpha).resize((w, h), Image.BILINEAR))
                    protect = np.asarray(Image.fromarray(protect).resize((w, h), Image.BILINEAR))
                self.finished = fx.finish_alpha(alpha, self.feather, self.shrink, self.sharp,
                                                scale, protect, self.edge_map)
            mask = self.finished
            if quick and mask.shape != (h, w):
                mask = np.asarray(Image.fromarray(mask).resize((w, h), Image.BILINEAR))
            if self.bg == fx.TRANSPARENT:
                view = fx.over_checker(fx.compose_transparent(view, mask, clean=not quick),
                                       tile=max(1, round(12 * w / self.work.shape[1])))
            else:
                if quick or self.background is None:
                    self.background = self._background((w, h))
                view = fx.compose(view, mask, self.background, clean=not quick)
        if quick:
            view = np.asarray(Image.fromarray(view).resize(self.work.shape[1::-1], Image.BILINEAR))
        return view

    def export(self, full, max_px):
        k = math.sqrt(max_px / (full.width * full.height)) if max_px else 1.0
        if k < 1:
            full = full.resize((max(1, round(full.width * k)), max(1, round(full.height * k))), Image.LANCZOS)
        out = fx.light_full(np.asarray(full), self.light, self._even(), self.light_map)
        if self.alpha is not None:
            a = fx.export_alpha(out, self.alpha, self.feather, self.shrink, self.sharp, self.edge_map)
            if self.bg == fx.TRANSPARENT:
                out = fx.compose_transparent(out, a)
            else:
                out = fx.compose(out, a, self._background(full.size))
        return Image.fromarray(out)

    def finish(self, full, max_px, save=None):
        pixels = full.width * full.height
        px = min(pixels, max_px or pixels)
        for attempt in range(4):
            try:
                image = self.export(full, px)
                if save:
                    save(image)
                return image, bool(attempt)
            except MemoryError:
                px //= 2
                if attempt == 3 or px < 1_500_000:
                    raise
                gc.collect()
