from __future__ import annotations

import argparse
from pathlib import Path

from ftdxscan.config import load_config


def main() -> int:
    parser = argparse.ArgumentParser(description="WX receive-only terminal weather fax")
    parser.add_argument("--demo", action="store_true", help="Synthetic fax; no hardware access")
    parser.add_argument(
        "--gui", action="store_true", help="Open the optional original graphical viewer"
    )
    parser.add_argument("--config", type=Path, help="Explicit FTdx receive configuration TOML")
    args = parser.parse_args()
    config = load_config(args.config)
    if args.gui:
        from .app import run_gui

        return run_gui(config, args.demo)
    from .pixels import make_preview
    from .receiver import Receiver
    from .terminal import WXApp

    preview = make_preview()
    WXApp(Receiver(config, demo=args.demo), preview=preview).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
