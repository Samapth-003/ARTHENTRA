"""Command line: ``python -m arthanetra <command>``."""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

from sqlalchemy import func, select

from .db import session_scope
from .models import IndustryNode, Observation, Source
from .settings import ROOT


def migrate() -> None:
    """Bring the database to the current schema."""
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(ROOT / "alembic.ini"), "head")


def setup(force: bool = False) -> None:
    """Create the tables and load the bundled data, if the database is empty or holds an older version of it."""
    from .ingestion import loader
    from .ingestion.refresh import issue_all

    migrate()
    with session_scope() as session:
        count = session.scalar(select(func.count(Observation.id)))
        if count and not force and loader.loaded_version(session) == loader.bundled_version():
            print(f"Database ready: {count:,} observations.")
            return
        # Loading again adds what is new. Corrections, uploads and refreshed releases stay.
        print("Updating to the data of this version ..." if count else "Loading the bundled official data ...")
        result = loader.load_snapshot(session)
        for error in result["errors"]:
            print("  problem:", error)
        session.flush()
        print("Validating forecasts ...")
        issued = issue_all(session)
        print(f"Ready. {session.scalar(select(func.count(Observation.id))):,} observations, {issued} forecasts issued.")


def _free(host: str, port: int) -> bool:
    with socket.socket() as probe:
        if os.name != "nt":
            # A port that was closed a moment ago counts as free, as it does for the servers themselves.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def serve(host: str, api_port: int, ui_port: int) -> int:
    """Start the API and the dashboard together. Ctrl+C stops both."""
    busy = [str(port) for port in (ui_port, api_port) if not _free(host, port)]
    if busy:
        print(
            f"Port {' and '.join(busy)} is already in use. ARTHANETRA may be running in another window. "
            "Close it, or choose other ports: serve --ui-port 8601 --api-port 8100",
            file=sys.stderr,
        )
        return 1
    setup()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])}
    # A plain "kill" must also stop the two programs started below.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    running = [
        subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "arthanetra.api.app:app", "--host", host, "--port", str(api_port)],
            env=env,
        ),
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                str(ROOT / "src/arthanetra/ui/app.py"),
                "--server.address",
                host,
                "--server.port",
                str(ui_port),
                "--server.headless",
                "true",
                "--browser.gatherUsageStats",
                "false",
            ],
            env=env,
            cwd=ROOT,
        ),
    ]
    print(
        f"\nDashboard: http://{'localhost' if host in {'127.0.0.1', '0.0.0.0'} else host}:{ui_port}"
        f"\nAPI docs:  http://localhost:{api_port}/docs\n"
    )
    try:
        while all(p.poll() is None for p in running):
            time.sleep(0.5)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        for p in running:
            p.terminate()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arthanetra", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="create the database and load the bundled data").add_argument(
        "--force", action="store_true", help="load again; existing rows are not duplicated"
    )
    run = commands.add_parser("serve", help="start the API and dashboard")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--api-port", type=int, default=8000)
    run.add_argument("--ui-port", type=int, default=8501)
    live = commands.add_parser("refresh", help="look for new official releases")
    live.add_argument("--source", action="append", help="only this source; may be repeated")
    live.add_argument("--every-hours", type=float, help="keep running and refresh on this interval")
    commands.add_parser("collect", help="add new releases to data/extracted (used by the daily job on GitHub)")
    commands.add_parser("save-checks", help="save the forecast checks in data/validation for a fast first start")
    load = commands.add_parser("import", help="import a folder or workbook made from data/templates")
    load.add_argument("path", type=Path)
    listed = commands.add_parser("import-exchange", help="import an NSE or BSE issuer CSV that you downloaded")
    listed.add_argument("path", type=Path)
    listed.add_argument("--exchange", choices=["NSE", "BSE"], required=True)
    listed.add_argument("--board", default="main")
    listed.add_argument("--evidence-url", required=True, help="where the file was downloaded")
    question = commands.add_parser("ask", help="ask a research question")
    question.add_argument("question")
    study = commands.add_parser("evaluate", help="write docs/EVALUATION.md from a fresh validation run")
    study.add_argument("--output", type=Path, default=ROOT / "docs" / "EVALUATION.md")
    brief = commands.add_parser("report", help="write a brief")
    brief.add_argument("industry")
    brief.add_argument("--as-of", type=date.fromisoformat)
    brief.add_argument("--output", type=Path, required=True, help="a .pdf, .csv, .md or .zip file")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        # A Windows console may not know the rupee sign. That must not stop the command.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    if args.command == "setup":
        setup(args.force)
        return 0
    if args.command == "serve":
        return serve(args.host, args.api_port, args.ui_port)
    if args.command == "collect":
        from .ingestion.collect import collect

        results = collect(date.today())
        for name, outcome in results.items():
            print(f"{name}: {outcome}")
        return 1 if all(r.startswith("failed") for r in results.values()) else 0
    if args.command == "save-checks":
        from .forecasting.saved import ship

        print(f"Saved {ship()} forecast checks in data/validation.")
        return 0
    setup()
    if args.command == "refresh":
        return _refresh(args)
    with session_scope() as session:
        if args.command == "import":
            from .ingestion.importer import PackImporter, read_folder, read_workbook

            tables = read_folder(args.path) if args.path.is_dir() else read_workbook(args.path.read_bytes())
            report = PackImporter(session, "cli").run(tables)
            print(json.dumps({"added": report.added, "unchanged": report.unchanged, "errors": report.errors}, indent=1))
            return 1 if report.errors else 0
        if args.command == "import-exchange":
            from .ingestion.exchange import import_listing

            print(
                json.dumps(
                    import_listing(
                        session, args.path.read_text(encoding="utf-8-sig"), args.exchange, args.evidence_url, args.board
                    ),
                    indent=1,
                )
            )
        elif args.command == "ask":
            from .research.ask import ask

            answer = ask(session, args.question)
            print(answer["answer"])
            for i, s in enumerate(answer["sources"], 1):
                print(f"[{i}] {s['title']} {s['locator']} {s['url']}")
        elif args.command == "evaluate":
            from .forecasting.report import write_evaluation

            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(write_evaluation(session), encoding="utf-8")
            print(f"Wrote {args.output}")
        elif args.command == "report":
            from .research import report as r

            render = {
                ".pdf": r.to_pdf,
                ".csv": r.to_csv,
                ".zip": r.to_snapshot,
                ".md": lambda b: r.to_markdown(b).encode(),
            }
            if args.output.suffix not in render:
                parser.error("the output must end in .pdf, .csv, .md or .zip")
            if session.scalar(select(IndustryNode.id).where(IndustryNode.code == args.industry)) is None:
                parser.error(f"unknown industry {args.industry!r}")
            args.output.write_bytes(render[args.output.suffix](r.build(session, args.industry, as_of=args.as_of)))
            print(f"Wrote {args.output}")
    return 0


def _refresh(args) -> int:
    while True:
        try:
            return_code = _refresh_once(args.source)
        except Exception as exc:  # noqa: BLE001  one bad round must not end a refresh that runs for months
            if not args.every_hours:
                raise
            print(f"This round failed and will be tried again: {type(exc).__name__}: {exc}", file=sys.stderr)
            return_code = 1
        if not args.every_hours:
            return return_code
        time.sleep(args.every_hours * 3600)


def _refresh_once(only: list[str] | None) -> int:
    from .ingestion.refresh import refresh

    with session_scope() as session:
        results = refresh(session, only)
        print(json.dumps(results, indent=1, default=str))
        failed = [k for k, v in results.items() if isinstance(v, dict) and v["status"] == "failed"]
        for source in session.scalars(select(Source).where(Source.id.in_(failed))):
            print(f"{source.name}: last good refresh {source.last_success_at or 'never'}", file=sys.stderr)
    return 1 if failed else 0
