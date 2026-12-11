"""English display labels; persisted legacy values remain unchanged."""

ACCESS_LABELS = {
    "Brak": "Missing",
    "Blad pliku": "File error",
    "Zapisane": "Stored",
    "Nie test.": "Untested",
    "BLAD": "FAIL",
    "POMIN": "SKIP",
    "BRAK HASLA": "NO PASSWORD",
    "BLAD PLIKU": "FILE ERROR",
}


def access_label(value):
    suffix = " (not saved)"
    if value.endswith(suffix):
        return access_label(value[:-len(suffix)]) + suffix
    return ACCESS_LABELS.get(value, value)


AUDIT_LABELS = (
    ("kandydaci", "APT candidates"),
    ("symulacja_upgrade", "Planned upgrades"),
    ("ubuntu_security", "Ubuntu security"),
    ("held_candidates", "Held candidates"),
    ("restart", "Reboot required"),
)


def audit_summary(audit):
    return " | ".join(f"{label}={audit.get(key, '?')}" for key, label in AUDIT_LABELS)
