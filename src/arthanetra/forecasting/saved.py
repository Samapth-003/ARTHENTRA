"""Past-forecast checks that ship with the data, so that a fresh start does not repeat them.

Each file is named by a fingerprint of everything the checks depend on: the figures with their
release times, the definition breaks, the settings and the code of the methods. Any change to one of
them gives another name, and the checks run again. Nothing here can be out of date.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from ..settings import ROOT, get_settings
from . import backtest

_FIELDS = ("entity_id", "model", "horizon", "origin", "target", "issued", "resolved", "base", "predicted", "actual")


@lru_cache(maxsize=1)
def _code() -> str:
    digest = hashlib.sha256()
    for name in ("backtest.py", "models.py"):
        # Git on Windows can change line ends, which is not a change of code.
        digest.update((Path(__file__).parent / name).read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def _key(vintages, breaks, *settings) -> str:
    content = {
        e: [[p.isoformat(), [[r.isoformat(), v] for r, v in items]] for p, items in sorted(s.items())]
        for e, s in vintages.items()
    }
    limits = {e: [b.isoformat() for b in breaks.get(e, [])] for e in vintages}
    text = json.dumps([_code(), content, limits, repr(settings)], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def _pack(results: list[backtest.Result]) -> bytes:
    rows = [[v.isoformat() if isinstance(v, date) else v for v in (getattr(r, f) for f in _FIELDS)] for r in results]
    return gzip.compress(json.dumps(rows, separators=(",", ":")).encode(), mtime=0)


def _unpack(content: bytes) -> list[backtest.Result]:
    return [
        backtest.Result(
            *row[:3],
            date.fromisoformat(row[3]),
            date.fromisoformat(row[4]),
            datetime.fromisoformat(row[5]),
            datetime.fromisoformat(row[6]),
            *row[7:],
        )
        for row in json.loads(gzip.decompress(content))
    ]


def shipped_dir() -> Path:
    return ROOT / "data" / "validation"


def local_dir() -> Path:
    return get_settings().data_dir / "cache" / "checks"


def rolling_origin(vintages, breaks, *settings, hold_out: bool = False, wanted=backtest.MODELS):
    """``backtest.rolling_origin``, or its saved result for exactly these inputs."""
    vintages = dict(sorted(vintages.items()))
    name = _key(vintages, breaks, *settings, hold_out, wanted) + ".json.gz"
    for folder in (shipped_dir(), local_dir()):
        try:
            return _unpack((folder / name).read_bytes())
        except FileNotFoundError:
            continue
        except (OSError, ValueError, EOFError):  # a damaged file is worked out again
            continue
    results = backtest.rolling_origin(vintages, breaks, *settings, hold_out=hold_out, wanted=wanted)
    folder = local_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(_pack(results))
    files = sorted(folder.glob("*.json.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[60:]:
        old.unlink(missing_ok=True)
    return results


def ship() -> int:
    """Rebuild the bundled database from nothing and keep exactly the checks it used in ``data/validation``."""
    import tempfile

    from ..db import create_schema, get_engine, session_scope
    from ..ingestion import loader
    from ..ingestion.refresh import issue_all

    used: dict[str, bytes] = {}
    original = globals()["rolling_origin"]

    def recording(vintages, breaks, *settings, hold_out=False, wanted=backtest.MODELS):
        results = original(vintages, breaks, *settings, hold_out=hold_out, wanted=wanted)
        used[_key(dict(sorted(vintages.items())), breaks, *settings, hold_out, wanted) + ".json.gz"] = _pack(results)
        return results

    from . import service

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        engine = get_engine(f"sqlite:///{Path(folder, 'ship.db').as_posix()}")
        create_schema(engine)
        service.rolling_origin = recording
        try:
            with session_scope(engine) as session:
                loader.load_snapshot(session)
                session.flush()
                issue_all(session, fresh=True)
        finally:
            service.rolling_origin = original
            engine.dispose()
    target = shipped_dir()
    target.mkdir(parents=True, exist_ok=True)
    for old in target.glob("*.json.gz"):
        if old.name not in used:
            old.unlink()
    for name, content in used.items():
        if not (target / name).exists():
            (target / name).write_bytes(content)
    return len(used)
