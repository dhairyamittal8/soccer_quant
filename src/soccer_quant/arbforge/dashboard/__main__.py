"""CLI: `python -m soccer_quant.arbforge.dashboard [--port 8765]`, then open
http://127.0.0.1:8765. Read-only. Loopback only."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from soccer_quant.arbforge.dashboard.app import make_server
from soccer_quant.config.settings import load_settings


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - blocking server
    parser = argparse.ArgumentParser(prog="arbforge-dashboard", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    server = make_server(load_settings().arbforge, host=args.host, port=args.port)
    print(f"ArbForge dashboard (paper only) on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
