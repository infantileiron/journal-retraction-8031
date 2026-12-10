import argparse
import os

from app.domain.contracts import PROFILE


def parser():
    root = argparse.ArgumentParser(prog="python3 -m app", description=PROFILE["summary"])
    root.add_argument("--db", default=os.environ.get("CATALOG_DB", "data/catalog.sqlite3"),
                      help="SQLite state file")
    root.add_argument("--actor", default="local-operator")
    root.add_argument("--role", choices=("editor", "publisher", "viewer"), default="publisher")
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in {
        "seed": "Load the local sample data", "profile": "Print fields and operation names",
        "demo": "Run the sample catalog and query cases", "status": "Check database and active generation",
        "releases": "Inspect release and policy history",
    }.items():
        commands.add_parser(name, help=help_text)
    search = commands.add_parser("search", help="Run a query from JSON")
    search.add_argument("input")
    search.add_argument("--observe", action="store_true")
    preview = commands.add_parser("preview", help="Preview a staged policy on a draft snapshot")
    preview.add_argument("input")
    for name in ("ingest", "stage", "publish", "rollback", "operate"):
        edit = commands.add_parser(name, help="Apply a versioned JSON change")
        edit.add_argument("input")
        edit.add_argument("--key", required=True, help="Retry key, unique per actor")
    responses = commands.add_parser("feedback", help="Record feedback on a visible result")
    responses.add_argument("input")
    metrics = commands.add_parser("measurements", help="Read indicators for a released version")
    metrics.add_argument("generation", type=int)
    changes = commands.add_parser("deltas", help="Page through staged change metadata")
    changes.add_argument("--after", type=int, default=0)
    changes.add_argument("--ceiling", type=int)
    changes.add_argument("--limit", type=int, default=25)
    events = commands.add_parser("audit", help="Read the mutation trail")
    events.add_argument("--after", type=int, default=0)
    handover = commands.add_parser("handover", help="Read the adoption-rate shift handover sheet")
    handover.add_argument("--previous", default=None, help="Previous edition code, e.g. v1")
    handover.add_argument("--current", default=None, help="Current edition code, e.g. v2")
    handover_seed = commands.add_parser("handover-seed", help="Load the 2000/2001 handover scenario")
    handover_seed.add_argument("--with-third", action="store_true", help="Also create the third edition")
    handover_receipt = commands.add_parser("handover-receipt", help="Register an adoption/abandonment receipt")
    handover_receipt.add_argument("input")
    handover_receipt.add_argument("--key", default=None, help="Optional retry key for idempotent replay")
    handover_intake = commands.add_parser("handover-intake", help="Record the review seat intake")
    handover_intake.add_argument("input")
    handover_intake.add_argument("--key", default=None, help="Optional retry key for idempotent replay")
    handover_lookups = commands.add_parser("handover-lookups", help="Bulk-register result-bearing lookups")
    handover_lookups.add_argument("input")
    handover_lookups.add_argument("--key", default=None, help="Optional retry key for idempotent replay")
    serve = commands.add_parser("serve", help="Start the standard-library HTTP service")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", default=8000, type=int)
    serve.add_argument("--seed", action="store_true")
    return root
