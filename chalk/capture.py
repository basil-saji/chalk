import asyncio
from dataclasses import dataclass
import io
from itertools import batched
from math import ceil
import uuid

from PIL import Image, ImageChops

from .model import Frame, box_map, union


@dataclass(frozen=True)
class Screenshot:
    frame: Frame
    size: tuple
    png: bytes
    ocr_status: str
    fingerprint: Image.Image


def grab(pixels, include_layered=True):
    left, top, width, height = pixels
    if not include_layered:
        from PIL import ImageGrab

        return ImageGrab.grab((left, top, left+width, top+height), all_screens=True,
                              include_layered_windows=False)
    import mss

    with mss.MSS() as capture:
        shot = capture.grab({"left": left, "top": top, "width": width, "height": height})
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def signature(image):
    return image.resize((224, 144), Image.Resampling.BOX)


def blank_region(fingerprint, region):
    a, b, c, d = box_map(region, (0, 0, *fingerprint.size))
    tile = fingerprint.crop((ceil(a), ceil(b), int(c), int(d)))
    if tile.width < 4 or tile.height < 4:
        return False
    return all(high-low <= 16 for low, high in tile.getextrema())


def changed(original, current, region=None):
    if region:
        rect = tuple(round(v) for v in box_map(region, (0, 0, *original.size)))
        # Expand tiny targets so a change adjacent to a thin OCR line is visible.
        a, b, c, d = rect
        rect = (max(0, a-1), max(0, b-1), min(original.width, c+1), min(original.height, d+1))
        original, current = original.crop(rect), current.crop(rect)
    delta = ImageChops.difference(original, current)
    changed_pixels = [index for index, pixel in enumerate(batched(delta.tobytes(), 3)) if max(pixel) > 24]
    significant = len(changed_pixels)
    if region and significant >= 2:
        columns = [index % delta.width for index in changed_pixels]
        rows = [index // delta.width for index in changed_pixels]
        if max(columns)-min(columns) <= 1 and 2 <= max(rows)-min(rows) <= 10:
            # A narrow, short blinking caret is irrelevant to the underlying material.
            return False
    return significant >= max(2 if region else 10,
                              delta.width * delta.height * (.09 if region else .025))


def analyze(image, monitor, logical_size, pixels, crop=None, language=""):
    fingerprint = signature(image)
    region = (0, 0, *logical_size)
    if crop is not None:
        a, b, c, d = box_map(crop, (0, 0, *image.size))
        # Map the rounded physical crop bounds back to the logical overlay.
        px = (int(a), int(b), min(image.width, max(int(a)+1, round(c))),
              min(image.height, max(int(b)+1, round(d))))
        normalized = tuple(v * 1000 / image.size[i % 2] for i, v in enumerate(px))
        a, b, c, d = box_map(normalized, region)
        region = (a, b, c-a, d-b)
        image = image.crop(px)
        if image.width < 1000 and image.height < 760:
            factor = min(3, 1000/image.width, 760/image.height)
            image = image.resize((round(image.width*factor), round(image.height*factor)),
                                 Image.Resampling.LANCZOS)
    try:
        words = run_ocr(image, language)
        status = "available"
    except Exception as exc:
        words = ()
        status = f"OCR unavailable ({str(exc)[:140]}). Use visual grounding or speech."
    sent = image.copy()
    sent.thumbnail((2400, 1800), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    sent.save(output, format="PNG")
    frame = Frame("c"+uuid.uuid4().hex, monitor, logical_size, pixels, region, words)
    return Screenshot(frame, sent.size, output.getvalue(), status, fingerprint)


def run_ocr(image, language=""):
    from winrt.runtime import MTA, init_apartment, uninit_apartment

    init_apartment(MTA)
    try:
        return asyncio.run(_ocr(image, language))
    finally:
        uninit_apartment()


async def _ocr(image, language):
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter
    # Import projections needed for the result's Rect and vectors.
    import winrt.windows.foundation
    import winrt.windows.foundation.collections

    engine = (OcrEngine.try_create_from_language(Language(language)) if language else
              OcrEngine.try_create_from_user_profile_languages())
    if engine is None:
        raise RuntimeError("Install a Windows OCR language pack and check your language settings")
    image = image.copy()
    image.thumbnail((OcrEngine.max_image_dimension,) * 2)
    writer = DataWriter()
    writer.write_bytes(image.convert("RGBA").tobytes("raw", "BGRA"))
    bitmap = SoftwareBitmap.create_copy_with_alpha_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, *image.size, BitmapAlphaMode.IGNORE)
    try:
        result = await engine.recognize_async(bitmap)
        width, height = image.size
        items = []
        lines = []
        groups = []
        for i, line in enumerate(result.lines, 1):
            if i > 180 or len(items) >= 950:
                break
            words = []
            for j, word in enumerate(line.words, 1):
                if len(items)+len(words) >= 950:
                    break
                r = word.bounding_rect
                box = (max(0, r.x)*1000/width, max(0, r.y)*1000/height,
                       min(width, r.x+r.width)*1000/width,
                       min(height, r.y+r.height)*1000/height)
                if box[0] < box[2] and box[1] < box[3]:
                    words.append({"id": f"w{i}_{j}", "text": word.text,
                                  "bbox": tuple(round(v, 2) for v in box)})
            if not words:
                continue
            box = union([w["bbox"] for w in words])
            entry = {"id": f"l{i}", "text": line.text, "bbox": box}
            if not groups or not same_region(groups[-1][-1]["bbox"], box):
                groups.append([])
            groups[-1].append(entry)
            lines.append(entry)
            items.extend(words)
        regions = [{"id": f"r{i}", "text": "\n".join(line["text"] for line in group),
                    "bbox": union([line["bbox"] for line in group]),
                    "lines": [line["id"] for line in group]}
                   for i, group in enumerate(groups, 1)]
        return tuple(lines + regions + items)
    finally:
        bitmap.close()
        writer.close()


def same_region(previous, current):
    a, b, c, d = previous
    x, y, right, _ = current
    return (b <= y <= d + 1.5*(d-b) and
            min(c, right)-max(a, x) >= .45*min(c-a, right-x))
