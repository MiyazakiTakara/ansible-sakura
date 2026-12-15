"""Run the viewer: ``python -m sakura_reports_web [--config PATH]``.

Starts only with a valid configuration and a working sign-in method, and only
on a loopback address (the HTTPS proxy publishes it). Exits with status 2 and
a one-line reason otherwise.
"""
import argparse
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sakura-reports-web", description="Sakura Reports read-only viewer")
    parser.add_argument("--config", help="configuration file (default /etc/sakura-reports/config.toml)")
    args = parser.parse_args(argv)

    from .app import FailClosed, create_app
    from .auth import NotAvailable, from_config
    from .config import ConfigError, load
    from .store import ReportStore, UnsafeDirectory

    try:
        config = load(args.config)
        store = ReportStore(config.publication_dir)
        app = create_app(config, from_config(config), store)
    except (ConfigError, NotAvailable, UnsafeDirectory, FailClosed) as error:
        print(f"sakura-reports-web: refusing to start: {error}", file=sys.stderr)
        return 2

    import uvicorn  # pragma: no cover - reached only once a sign-in method exists
    uvicorn.run(app, host=config.host, port=config.port, server_header=False, date_header=False,
                proxy_headers=False, access_log=False, log_level="info")
    return 0  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
