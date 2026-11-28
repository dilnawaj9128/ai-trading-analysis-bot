"""Stage 49: localhost-only dashboard and existing Stage 48 API."""

import argparse
import os
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from backend.stage48_api import (
    DEFAULT_STAGE46,
    DEFAULT_STAGE47,
    PROJECT_ROOT,
    make_handler,
)

FRONTEND = PROJECT_ROOT / "frontend"
NIFTY_DATA = PROJECT_ROOT / "data" / "research" / "nifty50" / "live"

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/dashboard": ("index.html", "text/html; charset=utf-8"),
    "/market-lens": ("market-lens/index.html", "text/html; charset=utf-8"),
    "/market-lens/": ("market-lens/index.html", "text/html; charset=utf-8"),
    "/static/market-lens/style.css": ("market-lens/style.css", "text/css; charset=utf-8"),
    "/static/market-lens/app.js": ("market-lens/app.js", "application/javascript; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": (
        "app.js", "application/javascript; charset=utf-8"
    ),
}


def static_asset(path):
    """Only exact allowlisted paths can access frontend files."""
    return ASSETS.get(path)


def make_dashboard_handler(stage46_dir=DEFAULT_STAGE46,
                           stage47_dir=DEFAULT_STAGE47, *,
                           nifty_dir=NIFTY_DATA, upstox=None, option_token=None):
    APIHandler = make_handler(stage46_dir, stage47_dir)

    class DashboardHandler(APIHandler):
        def do_GET(self):
            parsed = urlsplit(self.path)

            asset = static_asset(parsed.path)

            if parsed.path in ("/api/nifty-option/quote", "/api/nifty-option/ladder"):
                from backend.nifty_option_quote import (
                    OptionQuoteError, fetch_nifty_option_ladder, fetch_nifty_option_quote,
                )

                ladder = parsed.path.endswith("/ladder")
                keys = ("expiry", "strikes") if ladder else ("expiry", "strike", "side")
                try:
                    params = parse_qs(parsed.query, strict_parsing=True, max_num_fields=len(keys))
                    if set(params) != set(keys) or any(len(params[key]) != 1 for key in keys):
                        raise ValueError("Invalid parameters")
                    values = {key: params[key][0] for key in keys}
                    if ladder:
                        result = fetch_nifty_option_ladder(
                            option_token, expiry=values["expiry"], strikes=values["strikes"].split(",")
                        )
                    else:
                        result = fetch_nifty_option_quote(option_token, **values)
                except ValueError:
                    error = "EXPIRY_AND_STRIKES_REQUIRED" if ladder else "EXPIRY_STRIKE_AND_SIDE_REQUIRED"
                    self.send_json(400, {"error": error})
                except OptionQuoteError as exc:
                    self.send_json(exc.status, {"error": exc.code, "ltp": None})
                else:
                    self.send_json(200, result)
                return

            if parsed.query and asset is None:
                self.send_json(404, {"error": "NOT_FOUND"})
                return

            if parsed.path == "/api/nifty":
                from backend.nifty_dashboard import build_nifty_snapshot

                self.send_json(200, build_nifty_snapshot(nifty_dir, upstox=upstox))
                return

            if asset is None:
                super().do_GET()
                return

            filename, content_type = asset
            file = FRONTEND / filename

            try:
                body = file.read_bytes()
            except OSError:
                self.send_json(503, {
                    "error": "DASHBOARD_ASSET_UNAVAILABLE"
                })
                return

            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "X-Content-Type-Options", "nosniff"
            )
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; "
                "script-src 'self'; "
                "style-src 'self'; "
                "connect-src 'self'; "
                "img-src 'self'; "
                "base-uri 'none'; "
                "form-action 'none'; "
                "frame-ancestors 'none'"
            )
            self.send_header(
                "Content-Length", str(len(body))
            )
            self.end_headers()
            self.wfile.write(body)

    return DashboardHandler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument(
        "--stage46-dir", type=Path, default=DEFAULT_STAGE46
    )
    parser.add_argument(
        "--stage47-dir", type=Path, default=DEFAULT_STAGE47
    )
    parser.add_argument(
        "--nifty-dir", type=Path, default=NIFTY_DATA,
        help="Directory containing the NIFTY monitor's latest.csv and predictions.db.",
    )
    parser.add_argument("--upstox-env", type=Path, help="Read UPSTOX_ACCESS_TOKEN from this env file.")
    args = parser.parse_args()

    if not 1024 <= args.port <= 65535:
        parser.error("Port must be between 1024 and 65535")

    token = os.environ.get("UPSTOX_ACCESS_TOKEN", "").strip()
    if not token and args.upstox_env and args.upstox_env.is_file():
        from dotenv import dotenv_values

        token = (dotenv_values(args.upstox_env).get("UPSTOX_ACCESS_TOKEN") or "").strip()

    upstox = None
    if token:
        from backend.nifty_upstox import UpstoxMinuteFeed

        upstox = UpstoxMinuteFeed(token)
    handler = make_dashboard_handler(
        args.stage46_dir, args.stage47_dir, nifty_dir=args.nifty_dir, upstox=upstox,
        option_token=token
    )
    server = ThreadingHTTPServer(
        ("127.0.0.1", args.port), handler
    )

    print(
        f"Dashboard: http://127.0.0.1:{args.port}/",
        flush=True
    )
    print(f"Market Lens: http://127.0.0.1:{args.port}/market-lens", flush=True)
    print(
        "Stage 49: LOCAL / READ ONLY / NO TRADE",
        flush=True
    )

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
