"""Application checks around manual maintenance, using the existing report runner."""
import subprocess

import sakura_parameters as params

PROTECTED = frozenset({
    "aktualizacje-instalacja.yml", "aktualizacje-pakiety.yml",
    "aktualizacje-security-kontrolowane.yml", "aktualizacje-dnf.yml",
    "restart-kontrolowany.yml",
})
REQUIRED = {
    "nginx-diagnostyka.yml": ("sakura_nginx_services", "sakura_nginx_url"),
    "apache-diagnostyka.yml": ("sakura_apache_services", "sakura_apache_url"),
    "mysql-diagnostyka.yml": ("sakura_mysql_services",),
    "postgresql-diagnostyka.yml": ("sakura_postgresql_services",),
    "glpi-diagnostyka.yml": ("sakura_glpi_services", "sakura_glpi_url"),
    "librenms-diagnostyka.yml": ("sakura_librenms_services", "sakura_librenms_url", "sakura_librenms_poller_heartbeat"),
    "moodle-diagnostyka.yml": ("sakura_moodle_services", "sakura_moodle_url", "sakura_moodle_cron_heartbeat"),
    "keycloak-diagnostyka.yml": ("sakura_keycloak_services", "sakura_keycloak_url"),
    "wazuh-diagnostyka.yml": ("sakura_wazuh_services", "sakura_wazuh_url"),
    "stalwart-diagnostyka.yml": ("sakura_stalwart_services", "sakura_stalwart_ports"),
    "semaphore-diagnostyka.yml": ("sakura_semaphore_services", "sakura_semaphore_url"),
    "docker-diagnostyka.yml": ("sakura_docker_containers",),
    "php-diagnostyka.yml": ("sakura_php_services",),
    "cron-audyt.yml": ("sakura_cron_services",),
    "certyfikaty-audyt.yml": ("sakura_tls_targets",),
}
SUPPLEMENTARY = {"cron-audyt.yml", "certyfikaty-audyt.yml"}


def plan(store, host):
    """Return only supported values. Never retain the complete hostvars dictionary."""
    effective = params.effective_values(store, host)
    checks = {}
    problems = {}
    for filename, required in REQUIRED.items():
        fields = params.PLAYBOOK_FIELDS[filename]
        values = {key: effective[key] for key in fields if key in effective}
        if not values:
            continue
        required = list(required)
        if filename == "stalwart-diagnostyka.yml" and isinstance(values.get("sakura_stalwart_ports"), list):
            if any(port in (465, 993) for port in values["sakura_stalwart_ports"]):
                required.append("sakura_stalwart_tls_host")
        missing = [key for key in required if not values.get(key)]
        if missing:
            problems[filename] = "Missing required settings: " + ", ".join(missing)
            continue
        try:
            checks[filename] = params.validate_mapping(values)
        except (ValueError, TypeError, RecursionError):
            problems[filename] = "Invalid or unsupported configuration"
    if not (set(checks) - SUPPLEMENTARY):
        problems["configuration"] = "No complete application diagnostic configured"
    return checks, problems


def record(host, filename, phase, status, note="", metrics=None, version=None):
    """One Before/After application check.

    metric_contract_version is the version the metrics were validated against:
    the diagnostic run's own version, or the current one for records without
    a run. Records saved before stage 1a have none and are read as version 1.
    """
    from sakura_report_registry import VERSION
    return {"host": host, "playbook": filename, "phase": phase, "status": status,
            "note": note, "metrics": metrics or {},
            "metric_contract_version": VERSION if version is None else version}


def passed(records):
    return bool(records) and all(item["status"] == "OK" for item in records)


def run_phase(store, cfg, host, checks, problems, phase, progress=None):
    from sakura_console import run_status
    from sakura_playbooks import manual_scope, manual_arguments
    from sakura_report_html import OPERATIONS_READ_ONLY

    results = [record(host, name, phase, "UNKNOWN", note) for name, note in sorted(problems.items())]
    for name in sorted(checks):
        if name not in REQUIRED or name not in OPERATIONS_READ_ONLY:
            raise ValueError("Invalid maintenance diagnostic.")
        if progress:
            progress(0, 0, phase + ": " + name)
        try:
            if manual_scope(store, name, host, "Run report") != {host}:
                raise ValueError("Diagnostic scope changed.")
            result = store.run_one(name, cfg, False, target=host, playbook=name,
                                   extra_args=manual_arguments(name, "Run report"), timeout=180)
            summaries = [event["hosts"] for event in result["events"] if event["type"] == "stats"]
            measured = [event for event in result["events"] if event["type"] == "operations"
                        and event.get("host") == host]
            if len(summaries) != 1 or set(summaries[0]) != {host} or len(measured) != 1:
                results.append(record(host, name, phase, "ERROR", "Missing or unexpected host measurement"))
            else:
                status = measured[0]["status"]
                if run_status([result]) == "BŁĄD":
                    status = "ERROR"
                results.append(record(host, name, phase, status,
                                      "Execution failed" if result["rc"] else "", measured[0]["metrics"],
                                      result.get("metric_contract_version")))
            if result["rc"] == 124:
                results.append(record(host, "remaining checks", phase, "UNKNOWN",
                                      "Interrupted or timed out; further checks not run"))
                break
        except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError):
            results.append(record(host, name, phase, "ERROR", "Diagnostic execution unavailable"))
    return results


def preflight(store, target):
    from sakura_cli import target_hosts, group_hosts
    from sakura_report_html import application_lines
    with store.lock():
        hosts = target_hosts(store, target)
        if not hosts <= group_hosts(store, "linux"):
            raise ValueError("Preflight requires a Linux inventory target.")
        cfg = store.config()
        ready = 0
        for host in sorted(hosts):
            print("Preflight: " + host, flush=True)
            try:
                checks, problems = plan(store, host)
                results = run_phase(store, cfg, host, checks, problems, "Before")
            except (ValueError, OSError, subprocess.SubprocessError, TypeError):
                results = [record(host, "configuration", "Before", "ERROR", "Inventory validation failed")]
            for line in application_lines({"application_checks": results}):
                print("  " + line, flush=True)
            ok = passed(results)
            ready += int(ok)
            print("  READY" if ok else "  BLOCKED", flush=True)
        print(f"Preflight ready: {ready}/{len(hosts)}. No maintenance executed, no mail sent.")
        return 0 if ready == len(hosts) else 1
