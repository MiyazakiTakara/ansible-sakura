"""Run the viewer: ``python -m sakura_reports_web [--config PATH] [--check]``.

``--check`` does everything a start does (configuration, accounts, sign-in methods,
publication directory) and exits 0 without listening. ``sakura-reports check``, install
and update use it as the service account before switching to new code.

Starts only with a valid configuration and a working sign-in method, and only
on a loopback address (the HTTPS proxy publishes it). Exits with status 2 and
a one-line reason otherwise.
"""
import argparse
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sakura-reports-web", description="Sakura Reports read-only viewer")
    parser.add_argument("--config", help="configuration file (default /etc/sakura-reports/config.toml)")
    parser.add_argument("--check", action="store_true", help="check that the viewer can start, then exit")
    args = parser.parse_args(argv)

    from .app import FailClosed, create_app
    from .auth import NotAvailable, Unavailable, from_config
    from .config import ConfigError, account_ids, load
    from .store import ReportStore, UnsafeDirectory

    try:
        config = load(args.config)
        owner, group = account_ids(config)
        store = ReportStore(config.publication_dir, owner, group)
        app = create_app(config, from_config(config), store)
    except (ConfigError, NotAvailable, UnsafeDirectory, FailClosed) as error:
        print(f"sakura-reports-web: refusing to start: {error}", file=sys.stderr)
        return 2
    except Unavailable as error:  # its text is an exception type only
        print(f"sakura-reports-web: refusing to start: the account database is unavailable ({error})",
              file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001 - fail closed; its text is not shown
        print(f"sakura-reports-web: refusing to start: unexpected {type(error).__name__}", file=sys.stderr)
        return 2

    if args.check:
        print("sakura-reports-web: ready to start")
        return 0
    import uvicorn  # pragma: no cover - tests stop before the server runs
    # proxy_headers stays off: client addresses come from auth.client_address and proxy.trusted only.
    uvicorn.run(app, host=config.host, port=config.port, server_header=False, date_header=False,
                proxy_headers=False, access_log=False, log_level="warning")
    return 0  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
