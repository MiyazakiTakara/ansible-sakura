"""Opt-in housekeeping for reports; never retry uncertain SMTP submissions."""
import datetime as dt
import hashlib
import json
import os
import re
import stat

REPORT_NAME = re.compile(r"[0-9]{8}T[0-9]{6}-[a-f0-9]{12}\.json")
MAX_ATTEMPTS = 4
RETRY_BATCH = 3
DELAYS = (900, 3600, 14400)


class RetryableMailError(OSError):
    pass


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def timestamp(value):
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Report time requires timezone.")
    return parsed.astimezone(dt.timezone.utc)


def fingerprint(cfg):
    values = [cfg.get(key, "") for key in ("smtp_host", "smtp_port", "smtp_tls",
                                          "smtp_user", "sender", "recipients")]
    return hashlib.sha256(json.dumps(values, ensure_ascii=True).encode()).hexdigest()


def validate_policy(cfg):
    days = cfg["report_retention_days"]
    keep = cfg["report_keep_latest"]
    retry = cfg["smtp_auto_retry"]
    if type(days) is not int or (days != 0 and not 30 <= days <= 3650):
        raise ValueError("Retention days must be 0 (disabled) or 30–3650.")
    if type(keep) is not int or not 20 <= keep <= 10000:
        raise ValueError("Keep-latest must be 20–10000.")
    if type(retry) is not bool:
        raise ValueError("Invalid automatic retry setting.")


def report_rows(store):
    rows = []
    skipped = 0
    for path in store.reports():
        try:
            info = path.lstat()
            if (not REPORT_NAME.fullmatch(path.name) or not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1):
                raise ValueError()
            report = store.load_report(path)
            finished = timestamp(report["finished"])
            status = report["delivery"]["status"]
            if not isinstance(status, str) or not isinstance(report["runs"], list) or not isinstance(report["title"], str):
                raise ValueError()
            rows.append((path, report, finished))
        except (ValueError, TypeError, KeyError, OSError, RecursionError):
            skipped += 1
    return rows, skipped


def retry_due(report, cfg, at):
    delivery = report["delivery"]
    if (not cfg["smtp_auto_retry"] or not cfg["smtp_host"] or
            not delivery["status"].startswith("Błąd") or delivery.get("retryable") is not True
            or delivery.get("fingerprint") != fingerprint(cfg)
            or type(delivery.get("attempts")) is not int or not 1 <= delivery["attempts"] < MAX_ATTEMPTS):
        return False
    try:
        return timestamp(delivery["retry_after"]) <= at
    except (ValueError, TypeError, KeyError):
        return False


def retry_locked(store, cfg, rows, at):
    eligible = sorted((row for row in rows if retry_due(row[1], cfg, at)), key=lambda row: row[2])
    attempted = sent = 0
    for path, report, _ in eligible[:RETRY_BATCH]:
        attempted += 1
        status = store.deliver(path, report, cfg, retry=True)
        sent += int(status == "Wysłano")
    return attempted, sent


def prune_candidates(cfg, rows, at):
    if not cfg["report_retention_days"]:
        return []
    cutoff = at - dt.timedelta(days=cfg["report_retention_days"])
    newest = sorted(rows, key=lambda row: (row[2], row[0].name), reverse=True)
    return [path for path, report, finished in newest[cfg["report_keep_latest"]:]
            if finished < cutoff and report["delivery"]["status"] in ("Wysłano", "Nie wysłano")]


def prune_locked(cfg, rows, at, apply=False, store=None):
    candidates = prune_candidates(cfg, rows, at)
    if apply:
        removed = []
        for path in candidates:
            path.unlink()
            removed.append(path.stem)
        if store is not None and removed:
            # Stage 11: a removed report is withdrawn from publication (410). Never raises.
            import sakura_publication
            sakura_publication.withdraw(store, removed)
    return len(candidates)


def maintain(store, *, wait_for_lock=0):
    """Called after scheduled executions, not by manual no-mail diagnostics."""
    with store.lock(wait=wait_for_lock) if wait_for_lock else store.lock():
        cfg = store.config()
        validate_policy(cfg)
        if not cfg["smtp_auto_retry"] and not cfg["report_retention_days"]:
            return
        rows, _ = report_rows(store)
        at = utcnow()
        attempted, sent = retry_locked(store, cfg, rows, at)
        rows, skipped = report_rows(store)
        removed = prune_locked(cfg, rows, at, apply=True, store=store)
        print(f"Housekeeping: retried {attempted}, sent {sent}, pruned {removed}, skipped {skipped} unsafe/invalid reports.")


def command(store, args):
    from sakura_smtp_vault import storage_state
    with store.lock():
        if args.action == "migrate-smtp":
            state = storage_state(store.raw_config())
            if state == "legacy plaintext":
                store.save(store.config())
                if storage_state(store.raw_config()) != "vault":
                    raise ValueError("SMTP migration could not be verified.")
                print("SMTP password encrypted and verified. No email sent.")
            else:
                print("SMTP password storage: " + state + ". No migration needed.")
            return 0
        cfg = store.config()
        validate_policy(cfg)
        if args.action == "configure":
            if args.retention_days is None and args.keep_latest is None and args.retry is None:
                raise ValueError("Specify at least one housekeeping setting.")
            if args.retention_days is not None:
                cfg["report_retention_days"] = args.retention_days
            if args.keep_latest is not None:
                cfg["report_keep_latest"] = args.keep_latest
            if args.retry is not None:
                cfg["smtp_auto_retry"] = args.retry == "on"
            validate_policy(cfg)
            store.save(cfg)
            print("Housekeeping policy saved. No reports removed or mail sent.")
            return 0
        rows, skipped = report_rows(store)
        at = utcnow()
        if args.action == "status":
            print("SMTP password storage: " + storage_state(store.raw_config()))
            print("Retention: " + (str(cfg["report_retention_days"]) + " days" if cfg["report_retention_days"] else "disabled"))
            print("Keep latest: " + str(cfg["report_keep_latest"]))
            print("Automatic retry: " + ("enabled" if cfg["smtp_auto_retry"] else "disabled"))
            print("Due retries: " + str(sum(retry_due(report, cfg, at) for _, report, _ in rows)))
            print("Retention candidates: " + str(len(prune_candidates(cfg, rows, at))))
            print("Unsafe or invalid reports skipped: " + str(skipped))
        elif args.action == "retry":
            attempted, sent = retry_locked(store, cfg, rows, at)
            print(f"Due retries attempted: {attempted}; sent: {sent}. No playbooks executed.")
            return int(attempted != sent)
        elif args.action == "prune":
            if args.apply != (args.confirm == "PRUNE"):
                raise ValueError("Pruning requires --apply --confirm PRUNE.")
            count = prune_locked(cfg, rows, at, apply=args.apply, store=store)
            print(("Removed: " if args.apply else "Would remove: ") + str(count) +
                  f" reports. Unsafe or invalid skipped: {skipped}.")
        return 0
