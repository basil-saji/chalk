import asyncio
import atexit
import base64
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from functools import cached_property
from hashlib import blake2b
import io
from itertools import batched
from math import ceil
from queue import Queue
from threading import Lock, Thread
import uuid

from PIL import Image, ImageChops

from .model import Frame, box_map, union


_ocr_work = Queue()
_ocr_lock = Lock()
_ocr_thread = None
_ocr_loop = None
_ocr_engines = {}
_processed = OrderedDict()


@dataclass(frozen=True)
class Screenshot:
    frame: Frame
    size: tuple
    png: bytes | None
    ocr_status: str
    fingerprint: Image.Image
    raster: Image.Image | None = None

    @cached_property
    def png_bytes(self):
        if self.png is not None:
            return self.png
        stream = io.BytesIO()
        self.raster.save(stream, "PNG")
        return stream.getvalue()

    @cached_property
    def aspect_media(self):
        if self.raster is None:
            return self.size, "data:image/png;base64," + base64.b64encode(self.png_bytes).decode("ascii")
        return self._jpeg(self.raster)

    @cached_property
    def square_media(self):
        # Savant sometimes gives image pixels as normalized values. Keep the now-identical scales.
        if self.raster is None:
            with Image.open(io.BytesIO(self.png_bytes)) as source:
                square = source.resize((1000, 1000), Image.Resampling.BICUBIC)
        else:
            square = self.raster.resize((1000, 1000), Image.Resampling.BICUBIC)
        return self._jpeg(square)

    @staticmethod
    def _jpeg(image):
        stream = io.BytesIO()
        rgb = image if image.mode == "RGB" else image.convert("RGB")
        rgb.save(stream, "JPEG", quality=91, subsampling=0)
        return image.size, "data:image/jpeg;base64," + base64.b64encode(stream.getvalue()).decode("ascii")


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


def analyze(image, monitor, logical_size, pixels, crop=None, language="", fingerprint=None):
    return on_ocr_thread(_analyze, image, monitor, logical_size, pixels,
                         tuple(crop) if crop is not None else None, language, fingerprint)


def on_ocr_thread(task, *args):
    global _ocr_thread
    future = Future()
    with _ocr_lock:
        if _ocr_thread is None:
            _ocr_thread = Thread(target=_ocr_worker, name="chalk-ocr", daemon=True)
            _ocr_thread.start()
        _ocr_work.put((future, task, args))
    return future.result()


def _ocr_worker():
    global _ocr_loop
    while (work := _ocr_work.get()) is not None:
        future, task, args = work
        try:
            future.set_result(task(*args))
        except Exception as exc:
            future.set_exception(exc)
    _processed.clear()
    _ocr_engines.clear()
    if _ocr_loop is not None:
        from winrt.runtime import uninit_apartment

        _ocr_loop.close()
        _ocr_loop = None
        uninit_apartment()


@atexit.register
def _stop_ocr():
    if _ocr_thread is not None:
        _ocr_work.put(None)
        _ocr_thread.join(timeout=2)


def _analyze(image, monitor, logical_size, pixels, crop, language, fingerprint):
    # A perceptual match is unsuitable for reusing OCR coordinates. Exact bits and
    # display geometry must match, including the monitor and any crop.
    digest = blake2b(image.tobytes(), digest_size=16).digest()
    key = (digest, image.size, image.mode, monitor, logical_size, pixels, crop, language)
    if key in _processed:
        _processed.move_to_end(key)
        return _processed[key]
    fingerprint = fingerprint if fingerprint is not None else signature(image)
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
        words = _run_ocr(image, language)
        status = "available"
    except Exception as exc:
        words = ()
        status = f"OCR unavailable ({str(exc)[:140]}). Use visual grounding or speech."
    sent = image
    if image.width > 2400 or image.height > 1800:
        sent = image.copy()
        sent.thumbnail((2400, 1800), Image.Resampling.LANCZOS)
    frame = Frame("c"+uuid.uuid4().hex, monitor, logical_size, pixels, region, words)
    shot = Screenshot(frame, sent.size, None, status, fingerprint, sent)
    if status == "available":
        _processed[key] = shot
        while len(_processed) > 6:
            _processed.popitem(last=False)
    return shot


def run_ocr(image, language=""):
    return on_ocr_thread(_run_ocr, image, language)


def _run_ocr(image, language):
    global _ocr_loop
    if _ocr_loop is None:
        from winrt.runtime import MTA, init_apartment

        init_apartment(MTA)
        _ocr_loop = asyncio.new_event_loop()
    return _ocr_loop.run_until_complete(_ocr(image, language))


async def _ocr(image, language):
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter
    # Import projections needed for the result's Rect and vectors.
    import winrt.windows.foundation
    import winrt.windows.foundation.collections

    engine = _ocr_engines.get(language)
    if engine is None:
        engine = (OcrEngine.try_create_from_language(Language(language)) if language else
                  OcrEngine.try_create_from_user_profile_languages())
    if engine is None:
        raise RuntimeError("Install a Windows OCR language pack and check your language settings")
    if len(_ocr_engines) >= 4 and language not in _ocr_engines:
        _ocr_engines.pop(next(iter(_ocr_engines)))
    _ocr_engines[language] = engine
    if max(image.size) > OcrEngine.max_image_dimension:
        image = image.copy()
        image.thumbnail((OcrEngine.max_image_dimension,) * 2)
    if image.mode != "RGB":
        image = image.convert("RGB")
    writer = DataWriter()
    # The bitmap ignores alpha, so Pillow can pack BGR plus padding directly from RGB.
    writer.write_bytes(image.tobytes("raw", "BGRX"))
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
