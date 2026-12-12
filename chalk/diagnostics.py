import logging
import json
import math
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path


log = logging.getLogger("chalk")
_visual_debug = os.environ.get("CHALK_VISUAL_DEBUG") == "1"


def enable_visual_debug():
    global _visual_debug
    _visual_debug = True


def visual_trace(stage, action=None, *, reason=None, rect=None):
    if not _visual_debug:
        return
    details = {"stage": stage}
    if reason is not None:
        details["reason"] = reason
    if action is not None:
        args = action.args
        target = args.get("target")
        details.update(tool=action.tool, surface=action.surface, duration_ms=action.duration,
                       has_capture=bool(args.get("capture_id")), anchored=bool(action.anchor),
                       point_count=len(args["points"]) if isinstance(args.get("points"), list) else 0)
        if isinstance(target, dict):
            ids = target.get("ids")
            details["ocr_reference_count"] = len(ids) if isinstance(ids, list) else 0
            details["coordinate_order"] = ("yxyx" if target.get("coordinate_space") == "gemini_1000"
                                           else "xyxy")
        box = args.get("bbox")
        if isinstance(box, (tuple, list)) and len(box) == 4 and all(
                type(v) in (int, float) and math.isfinite(v) for v in box):
            details["bbox"] = [round(v, 2) for v in box]
    if rect is not None:
        details["logical_rect"] = [round(v, 2) for v in rect]
    log.info("visual_debug %s", json.dumps(details, separators=(",", ":")))
log.addHandler(logging.NullHandler())


def log_path():
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return local / "Chalk" / "logs" / "chalk.log"


def start_logging(path=None):
    if any(isinstance(handler, RotatingFileHandler) for handler in log.handlers):
        return True
    path = path or log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=512 * 1024, backupCount=3, encoding="utf-8")
    except OSError:
        return False
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s",
                                           datefmt="%Y-%m-%dT%H:%M:%S%z"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False
    return True
