"""Repository identities for a distribution's CycloneDX inventory."""

import re
from urllib.parse import quote


def cpe_value(value):
    # CPE 2.3 formatted strings quote reserved characters, including Debian epochs.
    if value == "-":
        return r"\-"
    return re.sub(r"[^a-zA-Z0-9._-]", lambda match: "\\" + match[0], value)


def identify(component, host, project_id, distribution, vendor):
    name = component["name"]
    version = component.get("version")
    slug = quote(name, safe="")
    namespace = quote(distribution, safe="")
    purl = f"pkg:generic/{namespace}/{slug}"
    tag = f"{host}/{namespace}/{project_id}/{slug}"
    swid = {"name": name, "tagVersion": 1}
    if version:
        encoded = quote(version, safe="")
        purl += "@" + encoded
        tag += "/" + encoded
        swid["version"] = version
        component["cpe"] = (
            f"cpe:2.3:a:{cpe_value(vendor)}:{cpe_value(name)}:{cpe_value(version)}"
            f":*:*:*:*:{cpe_value(distribution)}:*:*"
        )
    swid["tagId"] = tag
    component["purl"] = purl
    component["swid"] = swid
