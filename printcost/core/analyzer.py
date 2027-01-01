import io
import os
import shutil
import subprocess
import tempfile

import numpy as np
from PIL import Image

try:
    import fitz 
except ImportError:
    fitz = None

RENDER_DPI = 150
COLOR_SPREAD = 0.12
_LEVELS = np.arange(256, dtype=np.float64) / 255.0
_GRAY_WEIGHTS = tuple(_LEVELS * w for w in (0.299, 0.587, 0.114))
_INV_PEAK = 1.0 / np.maximum(1, np.arange(256))


class AnalysisError(Exception):
    pass


def rgb_array_to_cmyk_coverage(rgb_array: np.ndarray, mode: str = "color"):
    """Accumulate every RGB pixel in bounded strips, without full-page float buffers."""
    pixels = np.asarray(rgb_array, dtype=np.uint8).reshape(-1, 3)
    count = len(pixels)
    cyan = magenta = yellow = black = 0.0
    colored = 0
    for start in range(0, count, 65536):
        r, g, b = pixels[start:start + 65536].T
        if mode == "grayscale":
            # Luminance is linear, so only three integer sums are needed.
            black += sum(w * int((255 - ch).sum()) for w, ch in
                         zip((0.299, 0.587, 0.114), (r, g, b))) / 255
            continue
        if mode == "bw":
            # Keep the original floating-point order for pixels on the 50% threshold.
            wr, wg, wb = _GRAY_WEIGHTS
            black += np.count_nonzero(wr[r] + wg[g] + wb[b] < 0.5)
            continue
        peak = np.maximum(np.maximum(r, g), b)
        black += int((255 - peak).sum()) / 255
        low = np.minimum(np.minimum(r, g), b)
        if np.array_equal(peak, low):
            continue  # neutral grays contribute only black
        colored += np.count_nonzero(peak - low > COLOR_SPREAD * 255)
        # C = (peak - R) / peak, likewise for M and Y. Pure black has zero numerator.
        inv = _INV_PEAK[peak]
        cyan += float(((peak - r) * inv).sum())
        magenta += float(((peak - g) * inv).sum())
        yellow += float(((peak - b) * inv).sum())
    return {"C": cyan / count, "M": magenta / count, "Y": yellow / count,
            "K": float(black / count), "color_frac": float(colored / count)}


def analyze_pdf(path: str, progress_cb=None, mode: str = "color", pages=None, cached=None):
    """Return coverage by page index. Unrequested pages stay None until needed."""
    if fitz is None:
        raise AnalysisError("PyMuPDF (fitz) is not installed. Run: pip install pymupdf")

    zoom = RENDER_DPI / 72.0
    mat = fitz.Matrix(zoom, zoom)
    with fitz.open(path) as doc:
        if not len(doc):
            raise AnalysisError("The PDF has no pages.")
        coverage = list(cached) if cached is not None and len(cached) == len(doc) else [None] * len(doc)
        wanted = dict.fromkeys(pages) if pages else range(1, len(doc) + 1)
        if any(n < 1 or n > len(doc) for n in wanted):
            raise AnalysisError("Page selection is outside this document. Open the file again.")
        missing = [n for n in wanted if coverage[n - 1] is None]
        for i, n in enumerate(missing, 1):
            pix = doc[n - 1].get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
            # The borrowed view must be consumed while the pixmap is still alive.
            samples = pix.samples_mv if hasattr(pix, "samples_mv") else pix.samples
            coverage[n - 1] = rgb_array_to_cmyk_coverage(np.frombuffer(samples, np.uint8), mode)
            del samples, pix
            if progress_cb:
                progress_cb(i, len(missing))
        return coverage


def _soffice_path():
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    common_paths = [
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        "/usr/bin/soffice",
        "/usr/lib/libreoffice/program/soffice",
    ]
    for path in common_paths:
        if os.path.exists(path):
            return path
    return None

def is_libreoffice_available() -> bool:
    return _soffice_path() is not None


def convert_docx_to_pdf(docx_path: str, out_dir: str) -> str:
    soffice = _soffice_path()
    if not soffice:
        raise AnalysisError("LIBREOFFICE_MISSING")

    result = subprocess.run(
        [soffice, "--headless", "--norestore", "--convert-to", "pdf", "--outdir", out_dir, docx_path],
        capture_output=True, text=True, timeout=120,
    )
    base = os.path.splitext(os.path.basename(docx_path))[0]
    out_pdf = os.path.join(out_dir, base + ".pdf")
    if result.returncode != 0 or not os.path.exists(out_pdf):
        raise AnalysisError(f"LibreOffice conversion failed: {result.stderr.strip()}")
    return out_pdf


def analyze_docx_fallback(path: str, mode: str = "color"):
    try:
        import docx
    except ImportError:
        raise AnalysisError("python-docx is not installed. Run: pip install python-docx")

    document = docx.Document(path)

    # crude page count estimate: ~500 words per page
    word_count = sum(len(p.text.split()) for p in document.paragraphs)
    est_pages = max(1, round(word_count / 500))

    # flat assumption: typical text-only page ~= 5% black coverage
    TEXT_K_COVERAGE = 0.05
    pages_coverage = [{"C": 0.0, "M": 0.0, "Y": 0.0, "K": TEXT_K_COVERAGE, "color_frac": 0.0} for _ in range(est_pages)]

    # fold in embedded images, spread across the estimated pages
    image_parts = [rel.target_part for rel in document.part.rels.values()
                   if "image" in rel.reltype]
    for idx, part in enumerate(image_parts):
        try:
            img = Image.open(io.BytesIO(part.blob)).convert("RGB")
            cov = rgb_array_to_cmyk_coverage(np.array(img), mode=mode)
            target_page = idx % est_pages
            for ch in "CMYK":
                pages_coverage[target_page][ch] = max(pages_coverage[target_page][ch], cov[ch])
            pages_coverage[target_page]["color_frac"] = max(pages_coverage[target_page]["color_frac"], cov["color_frac"])
        except Exception:
            continue

    return pages_coverage, True  # True = approximate


def analyze_document(path: str, progress_cb=None):
    ext = os.path.splitext(path)[1].lower()

    if ext == ".pdf":
        return analyze_pdf(path, progress_cb), False

    if ext == ".docx":
        soffice = _soffice_path()
        if soffice:
            with tempfile.TemporaryDirectory() as tmp:
                pdf_path = convert_docx_to_pdf(path, tmp)
                return analyze_pdf(pdf_path, progress_cb), False
        else:
            return analyze_docx_fallback(path)

    raise AnalysisError(f"Unsupported file type: {ext}. Use a .pdf or .docx file.")


def compute_cost(pages_coverage, ink_prices: dict, paper_price_per_sheet: float, percentages: dict,
                 min_price_per_page=None, discount_pct: float = 0.0, ink_multiplier: float = 1.0,
                 min_price_color=None, color_threshold_pct: float = 0.5, page_numbers=None,
                 black_mix: float = 0.0, max_price_per_page=None, sheets=None):
    per_page = []
    ink_total = 0.0
    min_required = 0.0
    calculated_total = 0.0
    pct_factor = 1.0 + sum(percentages.values()) / 100.0
    paper_each = paper_price_per_sheet * sheets / len(pages_coverage) if sheets and pages_coverage else paper_price_per_sheet

    for idx, cov in enumerate(pages_coverage):
        boost = cov["K"] * black_mix
        page_ink_cost = sum(
            min(1.0, cov[ch] + (boost if ch in "CMY" else 0.0)) * ink_prices.get(ch, 0.0) for ch in "CMYK"
        ) * ink_multiplier
        is_color = cov.get("color_frac", 0.0) * 100.0 >= color_threshold_pct
        floor = min_price_color if (is_color and min_price_color) else min_price_per_page

        page_total = (page_ink_cost + paper_each) * pct_factor

        ink_total += page_ink_cost
        calculated_total += page_total
        min_required += floor or 0.0
        per_page.append({"coverage": cov, "ink_cost": page_ink_cost, "is_color": is_color,
                         "page_cost": page_total, "total": page_total,
                         "page": page_numbers[idx] if page_numbers else idx + 1})

    # The minimum only applies to the whole job: if the calculated total (after all
    # percentages) doesn't reach the sum of the per-page minimums, top up the difference.
    min_topup = max(0.0, min_required - calculated_total)

    num_pages = len(pages_coverage)
    paper_total = paper_price_per_sheet * (sheets or num_pages)
    subtotal = ink_total + paper_total

    category_amounts = {name: subtotal * (pct / 100.0) for name, pct in percentages.items()}
    gross = subtotal + sum(category_amounts.values()) + min_topup
    max_cut = max(0.0, gross - max_price_per_page * num_pages) if max_price_per_page else 0.0
    gross -= max_cut
    discount_amount = gross * (discount_pct / 100.0)

    return {
        "num_pages": num_pages,
        "sheets": sheets or num_pages,
        "color_pages": sum(1 for p in per_page if p["is_color"]),
        "per_page": per_page,
        "ink_total": ink_total,
        "ink_multiplier": ink_multiplier,
        "black_mix": black_mix,
        "paper_total": paper_total,
        "min_topup": min_topup,
        "max_cut": max_cut,
        "subtotal": subtotal,
        "percentages": percentages,
        "category_amounts": category_amounts,
        "gross": gross,
        "discount_pct": discount_pct,
        "discount_amount": discount_amount,
        "total": gross - discount_amount,
    }


def generate_preview(path: str, max_size=(280, 360)):
    ext = os.path.splitext(path)[1].lower()

    try:
        if ext == ".pdf":
            if fitz is None:
                return None
            doc = fitz.open(path)
            if len(doc) == 0:
                doc.close()
                return None
            pix = doc[0].get_pixmap(matrix=fitz.Matrix(1.2, 1.2), colorspace=fitz.csRGB, alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            doc.close()
            img.thumbnail(max_size)
            return img

        if ext == ".docx":
            soffice = _soffice_path()
            if not soffice:
                return None
            with tempfile.TemporaryDirectory() as tmp:
                pdf_path = convert_docx_to_pdf(path, tmp)
                doc = fitz.open(pdf_path)
                if len(doc) == 0:
                    doc.close()
                    return None
                pix = doc[0].get_pixmap(matrix=fitz.Matrix(1.2, 1.2), colorspace=fitz.csRGB, alpha=False)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                doc.close()
                img.thumbnail(max_size)
                return img
    except Exception:
        return None

    return None


def resolve_to_pdf(path: str):
    ext = os.path.splitext(path)[1].lower()

    if ext == ".pdf":
        return path, False

    if ext == ".docx":
        soffice = _soffice_path()
        if not soffice:
            return None, True
        tmp_dir = make_temp_dir()
        pdf_path = convert_docx_to_pdf(path, tmp_dir)
        return pdf_path, False

    raise AnalysisError(f"Unsupported file type: {ext}. Use a .pdf or .docx file.")


def get_pdf_page_count(pdf_path: str) -> int:
    with fitz.open(pdf_path) as doc:
        return len(doc)


def render_preview(page, max_size=(280, 360), scale: float = 1.2):
    # Limit the intermediate raster even on poster-sized PDFs. Keep a small
    # oversample for text antialiasing. Analysis and printing have their own DPI.
    rect = page.rect
    scale = min(scale, 1.5 * min(max_size[0] / rect.width, max_size[1] / rect.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    img.thumbnail(max_size)
    return img


def render_pdf_page(pdf_path: str, page_index: int, max_size=(280, 360), scale: float = 1.2):
    with fitz.open(pdf_path) as doc:
        if 0 <= page_index < len(doc):
            return render_preview(doc[page_index], max_size, scale)


def inspect_pdf(pdf_path, detect_size=True):
    """Collect the initial preview and paper information with one file open."""
    with fitz.open(pdf_path) as doc:
        if not len(doc):
            raise AnalysisError("The PDF has no pages.")
        page = doc[0]
        inches = (page.rect.width / 72, page.rect.height / 72)
        size = _common_page_size(doc, 50) if detect_size else None
        return len(doc), render_preview(page), (size, inches)


# ---------------- image / batch support ----------------

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

from PIL import ImageOps

IMAGE_EXTS = (".jpg", ".jpeg", ".jfif", ".jpe", ".png", ".bmp", ".webp", ".tif", ".tiff", ".heic", ".heif", ".avif")
DOC_EXTS = (".pdf", ".docx")
SUPPORTED_EXTS = DOC_EXTS + IMAGE_EXTS

GRID_FOR = {1: (1, 1), 2: (1, 2), 4: (2, 2)}
FIT_MARGIN_PT = 18
FIT_GAP_PT = 10
IMAGE_DPI = 300


def is_image(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in IMAGE_EXTS


def has_transparency(img: Image.Image) -> bool:
    if img.mode in ("RGBA", "LA"):
        return img.getchannel("A").getextrema()[0] < 255
    return img.mode == "P" and "transparency" in img.info


def load_image_rgb(path: str, keep_alpha: bool = False) -> Image.Image:
    with Image.open(path) as source:
        source.load()
        # exif_transpose and convert each copy even an already upright RGB photo.
        img = ImageOps.exif_transpose(source) if source.getexif().get(274, 1) != 1 else source
    if has_transparency(img):
        rgba = img if img.mode == "RGBA" else img.convert("RGBA")
        if keep_alpha:
            return rgba
        bg = Image.new("RGB", rgba.size, "white")
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img if img.mode == "RGB" else img.convert("RGB")


def _cell_rects(w, h, cols, rows, margin, gap):
    cw = (w - 2 * margin - gap * (cols - 1)) / cols
    ch = (h - 2 * margin - gap * (rows - 1)) / rows
    return [
        fitz.Rect(margin + c * (cw + gap), margin + r * (ch + gap),
                  margin + c * (cw + gap) + cw, margin + r * (ch + gap) + ch)
        for r in range(rows) for c in range(cols)
    ]


def _place_image(page, img: Image.Image, rect, fill: bool):
    cw, ch = rect.width, rect.height
    if (img.width > img.height) != (cw > ch):
        img = img.rotate(90, expand=True)

    if fill:
        target = cw / ch
        w, h = img.size
        if w / h > target:
            nw = int(h * target)
            left = (w - nw) // 2
            img = img.crop((left, 0, left + nw, h))
        else:
            nh = int(w / target)
            top = (h - nh) // 2
            img = img.crop((0, top, w, top + nh))
        dest = rect
    else:     # fit inside the cell, keep aspect ratio, centered
        s = min(cw / img.width, ch / img.height)
        dw, dh = img.width * s, img.height * s
        x0, y0 = rect.x0 + (cw - dw) / 2, rect.y0 + (ch - dh) / 2
        dest = fitz.Rect(x0, y0, x0 + dw, y0 + dh)

    max_w, max_h = int(dest.width / 72 * IMAGE_DPI), int(dest.height / 72 * IMAGE_DPI)
    if img.width > max_w or img.height > max_h:
        img.thumbnail((max_w, max_h), Image.LANCZOS)

    buf = io.BytesIO()
    if img.mode == "RGBA":
        img.save(buf, "PNG")
    else:
        img.save(buf, "JPEG", quality=92)
    page.insert_image(dest, stream=buf.getvalue())


def build_batch_pdf(paths, paper_w_in, paper_h_in, fill=False, per_page=1, progress_cb=None):
    """Merge images / PDFs / docx into one temp PDF. Returns (pdf_path, skipped_names)."""
    if fitz is None:
        raise AnalysisError("PyMuPDF (fitz) is not installed. Run: pip install pymupdf")

    short, long_ = sorted((paper_w_in * 72, paper_h_in * 72))
    cols, rows = GRID_FOR.get(per_page, (1, 1))
    margin, gap = (0, 0) if fill else (FIT_MARGIN_PT, FIT_GAP_PT)

    skipped = []
    with fitz.open() as out:
        slot = 0
        for index, p in enumerate(paths, 1):
            if progress_cb:
                progress_cb(index, len(paths))
            if not is_image(p):
                slot = 0
                try:
                    pdf, _ = resolve_to_pdf(p)
                    if pdf is None:
                        skipped.append(os.path.basename(p))
                        continue
                    with fitz.open(pdf) as src:
                        out.insert_pdf(src)
                except Exception:
                    skipped.append(os.path.basename(p))
                continue
            # Decode and release one photo at a time, including on four-up sheets.
            if slot == 0:
                page = None
            slot = (slot + 1) % per_page
            try:
                img = load_image_rgb(p, keep_alpha=True)
            except Exception:
                skipped.append(os.path.basename(p))
                continue
            if page is None:
                landscape = per_page == 1 and img.width > img.height
                w, h = (long_, short) if landscape else (short, long_)
                page = out.new_page(width=w, height=h)
                cells = iter(_cell_rects(w, h, cols, rows, margin, gap))
            _place_image(page, img, next(cells), fill)
            del img
        if len(out) == 0:
            raise AnalysisError("None of the selected files could be read.")
        pdf_path = os.path.join(make_temp_dir(), "batch.pdf")
        out.save(pdf_path)
    return pdf_path, skipped


def apply_preview_mode(img, mode: str = "color"):
    """Show a page the way it will print. Same rules as the cost estimate."""
    if img is None or mode == "color":
        return img
    gray = img.convert("L")  # same 0.299/0.587/0.114 weights as the analysis
    if mode == "grayscale":
        return gray.convert("RGB")
    return gray.point(lambda v: 0 if v < 128 else 255).convert("RGB")  # "bw": dark -> black, else white


# ---------------- temp file management ----------------

import glob
import threading
import time

_TEMP_DIRS = set()
_TEMP_LOCK = threading.Lock()


def make_temp_dir() -> str:
    path = tempfile.mkdtemp(prefix="printcost_")
    with _TEMP_LOCK:
        _TEMP_DIRS.add(path)
    return path


def cleanup_temp_dirs(keep_path=None):
    """Delete the temp folders this session created (except the one holding keep_path)."""
    keep = os.path.abspath(keep_path) if keep_path else None
    with _TEMP_LOCK:
        for d in list(_TEMP_DIRS):
            if keep and keep.startswith(os.path.abspath(d) + os.sep):
                continue
            shutil.rmtree(d, ignore_errors=True)
            _TEMP_DIRS.discard(d)


def cleanup_old_temp_dirs(max_age_hours: float = 24):
    """On startup: remove leftovers from earlier sessions."""
    cutoff = time.time() - max_age_hours * 3600
    for d in glob.glob(os.path.join(tempfile.gettempdir(), "printcost_*")):
        try:
            if os.path.getmtime(d) < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass



# ---------------- page selection ----------------

from printcost.core.pages import (
    parse_page_ranges, parse_page_plan, format_page_ranges, format_page_plan, group_copies, has_copies)

# ---------------- paper size detection ----------------

def get_document_page_size(pdf_path: str, sample_pages: int = 50):
    """Most common page size in the PDF as (short, long) inches, or None."""
    if fitz is None:
        return None
    with fitz.open(pdf_path) as doc:
        return _common_page_size(doc, sample_pages)


def _common_page_size(doc, sample_pages):
    counts = {}
    for i in range(min(len(doc), sample_pages)):
        r = doc[i].rect
        key = tuple(sorted((round(r.width / 72, 2), round(r.height / 72, 2))))
        counts[key] = counts.get(key, 0) + 1
    return max(counts, key=counts.get) if counts else None


def closest_paper(doc_size, paper_sizes, tolerance: float = 0.15):
    """Index of the paper closest to doc_size (short, long inches), or None if none is within tolerance."""
    best, best_d = None, None
    for i, p in enumerate(paper_sizes):
        short, long_ = sorted((p["width_in"], p["height_in"]))
        d = max(abs(short - doc_size[0]), abs(long_ - doc_size[1]))
        if best_d is None or d < best_d:
            best, best_d = i, d
    return best if best_d is not None and best_d <= tolerance else None


# ---------------- preview on the selected paper ----------------

from PIL import ImageDraw


def get_pdf_page_inches(pdf_path: str, page_index: int):
    """Physical size of one page as (width, height) in inches, or None."""
    if fitz is None:
        return None
    doc = fitz.open(pdf_path)
    try:
        if page_index < 0 or page_index >= len(doc):
            return None
        r = doc[page_index].rect
        return (r.width / 72.0, r.height / 72.0)
    finally:
        doc.close()


def fit_page_to_paper(img, page_inches, paper_w_in, paper_h_in, max_size=None):
    """Show a page the way it prints on a sheet of this paper: scaled to fit, centred, on a sheet-shaped canvas."""
    if img is None or not page_inches:
        return img
    dw, dh = page_inches
    short, long_ = sorted((paper_w_in, paper_h_in))
    landscape = dw > dh
    sw, sh = (long_, short) if landscape else (short, long_)
    s = min(sw / dw, sh / dh)
    ppi = img.width / dw
    W, H = max(1, round(sw * ppi)), max(1, round(sh * ppi))
    pw, ph = max(1, round(dw * s * ppi)), max(1, round(dh * s * ppi))

    page = img.convert("RGB").resize((pw, ph), Image.LANCZOS)
    sheet = Image.new("RGB", (W, H), "white")
    x, y = (W - pw) // 2, (H - ph) // 2
    sheet.paste(page, (x, y))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle([x, y, x + pw - 1, y + ph - 1], outline=(190, 198, 214))
    draw.rectangle([0, 0, W - 1, H - 1], outline=(150, 160, 180))
    if max_size:
        sheet.thumbnail(max_size, Image.LANCZOS)
    return sheet
