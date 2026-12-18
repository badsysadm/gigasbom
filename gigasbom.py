"""Export a GitLab group's repository inventory as CycloneDX 1.6 JSON."""

import argparse
import json
import logging
import os
import signal
import sys
from copy import copy
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from urllib.parse import quote, urlsplit
from uuid import uuid4

import requests
import yaml

from debian_metadata import enrich
from identifiers import identify

log = logging.getLogger(__name__)


class GitLab:
    def __init__(self, session, config, product=None):
        url = config["url"].rstrip("/")
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("Expected a GitLab URL such as https://git.example.com")
        product = product or {}
        self.distribution = product.get("name", "protego").strip().lower()
        self.vendor = product.get("vendor", "crpt").strip().lower()
        if not self.distribution or not self.vendor:
            raise ValueError("Product name and vendor must be non-empty")
        self.host = parsed.netloc.lower()
        self.api = url + "/api/v4"
        self.timeout = float(config.get("timeout", 30))
        self.threads = config.get("threads", 4)
        if type(self.threads) is not int or self.threads < 1:
            raise ValueError("gitlab.threads must be a positive integer")
        self.session = session
        if env := config.get("token_env"):
            if not os.getenv(env):
                raise ValueError("Missing GitLab token. Check the environment variable named by token_env")
            if parsed.scheme != "https":
                raise ValueError("Use HTTPS for authenticated GitLab access")
            session.headers["PRIVATE-TOKEN"] = os.environ[env]

    def get(self, path, params, *, optional_file=False):
        response = self.session.get(
            self.api + path, params=params, timeout=self.timeout, allow_redirects=False,
        )
        if optional_file and response.status_code == 404:
            return None
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError(f"{path}: unexpected HTTP {response.status_code}")
        return response

    def debian_file(self, path, filename, branch):
        log.info("Reading %s at %s", filename, branch)
        endpoint = f"{path}/repository/files/{quote(filename, safe='')}/raw"
        response = self.get(endpoint, {"ref": branch}, optional_file=True)
        if response is None:
            log.warning("%s: file-not-found", filename)
            return None
        return response.content.decode("utf-8-sig", errors="replace")

    def pages(self, path, **params):
        page = 1
        while True:
            log.info("GET %s (page %d)", path, page)
            response = self.get(path, dict(params, page=page, per_page=100))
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
        log.info("Tags: %d, MRs: %s, default branch: %s", len(tags),
                 props["merge_requests_count"], props["default_branch"] or "-")
        name = project["path_with_namespace"].rsplit("/", 1)[-1]
        component = {
            "type": "application",
            "bom-ref": f"gitlab:{self.host}:{project['id']}",
            "group": self.distribution,
            "name": name,
            "externalReferences": [{"type": "vcs", "url": url}],
            "properties": [
                {"name": "gitlab:" + key, "value": value} for key, value in props.items()
            ],
        }

        branch = project.get("default_branch") or "HEAD"
        changelog = self.debian_file(path, "debian/changelog", branch)
        control = self.debian_file(path, "debian/control", branch)
        log.info("Reading project license")
        details = self.get(path, {"license": "true"}).json()
        enrich(component, changelog, control, details)
        identify(component, self.host, project["id"], self.distribution, self.vendor)
        return component

    def collect(self, projects):
        keys = sorted(projects)
        workers = min(self.threads, len(keys))
        log.info("Found %d repositories, using %d threads", len(keys), workers)

        def process(client, index):
            project = projects[keys[index]]
            log.info("[%d/%d] %s", index + 1, len(keys), project["path_with_namespace"])
            return client.component(project)

        if workers == 1:
            return [process(self, i) for i in range(len(keys))]

        jobs = SimpleQueue()
        results = SimpleQueue()
        stopped = Event()
        for index in range(len(keys)):
            jobs.put(index)

        def worker():
            try:
                with requests.Session() as session:
                    session.headers.update(self.session.headers)
                    client = copy(self)
                    client.session = session
                    while not stopped.is_set():
                        try:
                            index = jobs.get_nowait()
                        except Empty:
                            return
                        results.put((index, process(client, index)))
            except Exception as error:
                stopped.set()
                results.put((None, error))

        # A blocked HTTP request must not delay CLI shutdown on Ctrl+C.
        threads = [Thread(target=worker, name=f"gitlab-{i + 1}", daemon=True)
                   for i in range(workers)]
        components = [None] * len(keys)
        try:
            for thread in threads:
                thread.start()
            for _ in keys:
                index, result = results.get()
                if index is None:
                    raise result
                components[index] = result
            for thread in threads:
                thread.join()
        finally:
            stopped.set()
        return components

    def inventory(self, group):
        log.info("Scanning GitLab group %s and subgroups", group)
        path = "/groups/" + quote(group, safe="")
        projects = {}
        for items, _ in self.pages(path + "/projects", include_subgroups="true",
                                   with_shared="false", archived="false",
                                   order_by="id", sort="asc"):
            for project in items:
                if not project.get("archived", False):
                    projects[project["id"]] = project
        if not projects:
            raise ValueError("No visible non-archived projects in the group")
        components = self.collect(projects)
        seen = {}
        for key, component in zip(sorted(projects), components):
            purl = component["purl"]
            if purl in seen:
                log.warning("Duplicate PURL %s for GitLab projects %s and %s",
                            purl, seen[purl], key)
            else:
                seen[purl] = key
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
        client = GitLab(session, gitlab, config.get("product"))
        with output.open("w", encoding="utf-8") as stream:
            bom = client.inventory(group)
            log.info("Writing %s", output)
            json.dump(bom, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    log.info("Exported %d repositories to %s", len(bom["components"]), output)


def stop(signum, frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(threadName)s] %(message)s",
                        datefmt="%H:%M:%S")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    args = parser.parse_args()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGQUIT):
        signal.signal(sig, stop)
    try:
        export(args.config)
    except SystemExit as error:
        log.warning("Export stopped by %s", signal.Signals(error.code - 128).name)
        raise
    except yaml.YAMLError:
        log.error("Invalid YAML in %s", args.config)
        sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.error("Export failed: %s", error)
        sys.exit(1)
