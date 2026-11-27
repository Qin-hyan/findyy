"""CLI: python -m findy.refactor migrate|status --config ..."""

from __future__ import annotations

import argparse
import json
import sys

from ..config import load_config
from ..db import Database
from .migrate import migration_status, run_shadow_migration


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m findy.refactor")
    parser.add_argument("--config", default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    migrate = sub.add_parser("migrate")
    migrate.add_argument("--no-backup", action="store_true")
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    db = Database(cfg.db_path)
    db.init_schema()
    if args.command == "status":
        print(json.dumps({"quality": "v8", **migration_status(db)}, ensure_ascii=False, indent=2))
        return 0
    result = run_shadow_migration(db, make_backup=not args.no_backup)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
