"""Read-only discovery and candidate inventory settings; no automatic writes."""
import json
import re
import shlex

import sakura_parameters as params
import sakura_playbooks as pb
from sakura_report_html import collect, row_issues

PLAYBOOK = "infrastruktura-discover.yml"


def proposals(metrics, effective):
    units = set(metrics.get("Detected service units", []))
    ports = set(metrics.get("Listening TCP ports", []))
    names = sorted({n for n in metrics.get("Candidate web names", []) if params.valid_host(n)})
    containers = sorted(set(metrics.get("Running containers", [])))
    candidate = {}
    notes = []

    def suggest(key, value):
        if key in effective:
            return
        try:
            candidate[key] = params.validate(key, value)
        except (ValueError, TypeError):
            notes.append("Invalid discovery candidate for " + key)

    def app_services(app, found):
        if found:
            suggest("sakura_" + app + "_services", sorted(found))

    web_host = names[0] if len(names) == 1 and 443 in ports else None
    if len(names) > 1:
        notes.append("Multiple web names: select endpoint and TLS targets manually.")
    if names and 443 not in ports:
        notes.append("No local TCP 443 listener: HTTPS endpoint not inferred.")
    if web_host:
        suggest("sakura_tls_targets", [{"host": web_host, "port": 443}])
    for app, found in (("nginx", units & {"nginx.service"}),
                       ("apache", units & {"apache2.service", "httpd.service"})):
        if found:
            app_services(app, found)
            if web_host:
                suggest("sakura_" + app + "_url", "https://" + web_host + "/")
                notes.append(app + ": verify expected HTTP status codes separately.")
            else:
                notes.append(app + ": HTTP endpoint requires selection.")
    app_services("mysql", units & {"mysql.service", "mariadb.service"})
    app_services("postgresql", units & {"postgresql.service"})
    app_services("php", {u for u in units if re.fullmatch(r"(?:php[0-9]+\.[0-9]+-fpm|php-fpm)\.service", u)})
    app_services("cron", units & {"cron.service", "crond.service"})
    if "wazuh-manager.service" in units:
        app_services("wazuh", units & {"wazuh-manager.service", "wazuh-indexer.service", "wazuh-dashboard.service"})
        notes.append("Wazuh: verify application endpoint and required component set.")
    if "stalwart-mail.service" in units:
        app_services("stalwart", {"stalwart-mail.service"})
        mail = sorted(ports & {25, 143, 465, 587, 993})
        if mail:
            suggest("sakura_stalwart_ports", mail)
        if web_host:
            suggest("sakura_stalwart_tls_host", web_host)
            notes.append("Stalwart: verify that the mail certificate uses the proposed TLS name.")
        else:
            notes.append("Stalwart: confirm mail TLS name and expected ports.")
    if "docker.service" in units:
        if containers:
            suggest("sakura_docker_containers", containers)
            notes.append("Docker: review which currently running containers should be expected.")
        else:
            notes.append("Docker: no running containers detected; choose expected containers manually.")
    semaphore = "semaphore.service" in units or any(
        re.search(r"(^|[_.-])semaphore([_.-]|$)", n.lower()) for n in containers)
    if semaphore:
        if "semaphore.service" in units:
            app_services("semaphore", {"semaphore.service"})
        elif "docker.service" in units:
            app_services("semaphore", {"docker.service"})
        notes.append("Semaphore: choose the actual HTTP endpoint; container name is only a hint.")
    if any(n in units for n in ("librenms.service", "librenms-scheduler.service", "librenms-dispatcher.service")):
        notes.append("LibreNMS: check required long-running services and independent poller freshness.")
    if "keycloak.service" in units:
        app_services("keycloak", {"keycloak.service"})
        notes.append("Keycloak: select the realm discovery or readiness endpoint.")
    return candidate, notes


def discover(store, target):
    expected = pb.manual_scope(store, PLAYBOOK, target, "Run report")
    print("Discovering " + target + ": " + ", ".join(sorted(expected)), flush=True)
    report = pb.run_manual(store, PLAYBOOK, target, "Run report", [], expected,
                           save=False, notify=False, timeout=180)
    hosts, tasks = collect(report)
    failures = 0
    partial = 0
    for host in sorted(expected):
        print("\n" + host)
        row = hosts.get(host, {})
        operation = row.get("operations")
        if not operation or row_issues(row, tasks)[0] == 0:
            print("  FAIL: discovery measurement unavailable")
            failures += 1
            continue
        metrics = operation["metrics"]
        for key in ("Detected service units", "Listening TCP ports",
                    "Candidate web names", "Running containers"):
            if key in metrics:
                print("  " + key + ": " + (", ".join(map(str, metrics[key])) or "(none)"))
        if operation["status"] != "OK":
            print("  WARN: partial discovery; no configuration proposal")
            partial += 1
            continue
        try:
            current = params.effective_values(store, host)
            candidate, notes = proposals(metrics, current)
        except (ValueError, OSError, TypeError):
            print("  WARN: could not validate proposal against inventory")
            partial += 1
            continue
        for note in notes:
            print("  Note: " + note)
        if candidate:
            print("  Review before executing (local inventory only):")
            print("  sakura config set-many " + shlex.quote(host) + " " +
                  shlex.quote(json.dumps(candidate, sort_keys=True, ensure_ascii=True)))
        else:
            print("  No new supported settings proposed.")
    if report["status"] == "BŁĄD" and not failures:
        failures += 1
    print("\nDiscovery finished. No inventory settings saved, no mail sent.")
    return 1 if failures else 2 if partial else 0
