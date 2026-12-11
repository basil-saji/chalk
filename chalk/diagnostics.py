import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path


log = logging.getLogger("chalk")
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
