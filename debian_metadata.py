"""Read the latest Debian changelog entry and repository-level control fields."""

import re

UNKNOWN = "unknown"
MISSING = "file-not-found"
FLAGS = (
    "XB-Private-Security-Function",
    "XB-Private-Attack-Surface",
)
FIELDS = FLAGS + (
    "XBS-Private-Deb-Source",
    "XBS-Private-Debian-Version",
    "XBS-Private-Build-Config",
    "XBS-Private-Compiler",
    "XBS-Private-Lang",
    "XBS-Private-Source-Origin",
    "XBS-Private-Source-Name",
    "XBS-Private-Repo-Host",
    "XBS-Private-Repo-Path",
)


def changelog_fields(text):
    if text is None:
        return {"changelog:author": MISSING, "changelog:version": MISSING}

    author = version = UNKNOWN
    header_seen = False
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if not line[0].isspace():
            if header_seen:
                break
            header_seen = True
            match = re.match(r"\S+\s+\(([^()\s]+)\)", line)
            if match:
                version = match[1]
        elif header_seen and line.startswith(" -- "):
            signature = re.match(r" -- (.+? <[^<>]+>)", line)
            if signature:
                author = signature[1].strip()
            break
    return {"changelog:author": author, "changelog:version": version}


def control_fields(text):
    if text is None:
        return {field: MISSING for field in FIELDS}

    # Unfold continuation lines and collect distinct values across binary stanzas.
    names = {field.lower(): field for field in FIELDS}
    values = {field: [] for field in FIELDS}
    current = None
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        if line.strip() and line[0].isspace():
            if current:
                values[current][-1] += " " + line.strip()
            continue
        key, sep, value = line.partition(":")
        current = names.get(key.lower()) if sep else None
        if current:
            values[current].append(value.strip())

    result = {}
    for field, entries in values.items():
        if field in FLAGS:
            flags = {value.strip().lower() for value in entries}
            if flags & {"true", "yes", "1"}:
                result[field] = "true"
            elif flags and flags <= {"false", "no", "0"}:
                result[field] = "false"
            else:
                result[field] = UNKNOWN
            continue
        distinct = dict.fromkeys(value.strip() or UNKNOWN for value in entries)
        # Dependency-Track deduplicates properties by group and name.
        for index, value in enumerate(distinct or [UNKNOWN], 1):
            key = field if index == 1 else f"{field}:{index}"
            result[key] = value
    return result


def enrich(component, changelog, control, project):
    fields = changelog_fields(changelog)
    version = fields["changelog:version"]
    author = fields["changelog:author"]
    if version not in (UNKNOWN, MISSING):
        component["version"] = version
    if author not in (UNKNOWN, MISSING):
        name, email = author.rsplit(" <", 1)
        contact = {"name": name.strip()}
        if re.fullmatch(r"[^@\s]+@[^@\s]+", email[:-1]):
            contact["email"] = email[:-1]
        component["authors"] = [contact]

    fields.update(control_fields(control))
    component["properties"].extend(
        {"name": "debian:" + key, "value": value} for key, value in fields.items()
    )

    info = project.get("license") or {}
    name = info.get("name") or info.get("nickname") or info.get("key")
    url = project.get("license_url")
    if name or url:
        license_data = {"name": name or "License file"}
        if url:
            license_data["url"] = url
        component["licenses"] = [{"license": license_data}]
