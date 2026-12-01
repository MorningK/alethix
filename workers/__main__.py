"""worker 包入口：uv run python -m workers [ingest|cleanup]"""

from __future__ import annotations

import sys

from workers import cleanup_worker, ingest_worker


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "ingest"
    if command == "cleanup":
        cleanup_worker.main(sys.argv[2:])
        return
    if command != "ingest":
        raise SystemExit(f"未知 worker: {command}")
    ingest_worker.main()


if __name__ == "__main__":
    main()
