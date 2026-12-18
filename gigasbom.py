"""Export a GitLab group's repository inventory as CycloneDX 1.6 JSON."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlsplit
from uuid import uuid4

import requests
import yaml


class GitLab:
    def __init__(self, session, config):
        url = config["url"].rstrip("/")
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username:
            raise ValueError("Expected a GitLab URL without credentials")
        self.api = url + "/api/v4"
        self.timeout = float(config.get("timeout", 30))
        self.session = session
        if env := config.get("token_env"):
            if not os.getenv(env):
                raise ValueError(f"Missing environment variable {env}")
            if parsed.scheme != "https":
                raise ValueError("Use HTTPS for authenticated GitLab access")
            session.headers["PRIVATE-TOKEN"] = os.environ[env]

    def pages(self, path, **params):
        page = 1
        while True:
            response = self.session.get(
                self.api + path, params=dict(params, page=page, per_page=100),
                timeout=self.timeout, allow_redirects=False,
            )
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError(f"{path}: unexpected HTTP {response.status_code}")
            items = response.json()
            if not isinstance(items, list):
                raise ValueError(f"{path}: expected a JSON array")
            yield items, response.headers.get("X-Total")
            next_page = response.headers.get("X-Next-Page")
            if next_page == "" or (next_page is None and len(items) < 100):
                return
            following = int(next_page) if next_page else page + 1
            if following <= page:
                raise ValueError(f"{path}: invalid next page")
            page = following

    def mr_count(self, path):
        count = 0
        for items, total in self.pages(path + "/merge_requests", scope="all", state="all"):
            if total and total.isdigit():
                return int(total)
            count += len(items)
        return count

    def component(self, project):
        path = f"/projects/{project['id']}"
        tags = sorted({
            tag["name"]
            for items, _ in self.pages(path + "/repository/tags")
            for tag in items
        })
        url = project["web_url"]
        props = {
            "url": url,
            "tags": json.dumps(tags, ensure_ascii=False),
            "merge_requests_count": str(self.mr_count(path)),
            "default_branch": project.get("default_branch") or "",
        }
        namespace, name = project["path_with_namespace"].rsplit("/", 1)
        return {
            "type": "application",
            "bom-ref": f"{self.api}/projects/{project['id']}",
            "group": namespace,
            "name": name,
            "externalReferences": [{"type": "vcs", "url": url}],
            "properties": [
                {"name": "gitlab:" + key, "value": value} for key, value in props.items()
            ],
        }

    def inventory(self, group):
        path = "/groups/" + quote(group, safe="")
        projects = {}
        for items, _ in self.pages(path + "/projects", include_subgroups="true",
                                   with_shared="false", order_by="id", sort="asc"):
            for project in items:
                projects[project["id"]] = project
        if not projects:
            raise ValueError("No visible projects in the group")
        components = [self.component(projects[key]) for key in sorted(projects)]
        root = self.api + path
        return {
            "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
            "serialNumber": uuid4().urn,
            "metadata": {"component": {
                "type": "application", "name": group, "bom-ref": root,
            }},
            "components": components,
            "dependencies": [{"ref": root, "dependsOn": [c["bom-ref"] for c in components]}],
        }


def export(config_path):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    output = config_path.parent / config["output"]
    if output.resolve() == config_path.resolve():
        raise ValueError("Output would overwrite the configuration")
    gitlab = config["gitlab"]
    group = str(gitlab["group"] or "").strip().strip("/")
    if not group:
        raise ValueError("Missing GitLab group")
    with requests.Session() as session:
        if bundle := gitlab.get("ca_bundle"):
            session.verify = str(config_path.parent / bundle)
        bom = GitLab(session, gitlab).inventory(group)
    with NamedTemporaryFile(dir=output.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_text(json.dumps(bom, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"{len(bom['components'])} repositories: {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    try:
        export(parser.parse_args().config)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
        sys.exit(f"Export failed: {error}")
