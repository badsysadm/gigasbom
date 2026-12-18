import json
import os
import unittest
from pathlib import Path
from threading import Barrier, current_thread
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests

from debian_metadata import FIELDS, changelog_fields, control_fields
from gigasbom import GitLab, export
from identifiers import identify


CHANGELOG = """acl (1:2.3.1-3+test1) unstable; urgency=medium

  * Updated.

 -- Иван Петров <ivan@example.org>  Fri, 18 Dec 2026 01:00:00 +0000

acl (2.3.1-2) stable; urgency=low

 -- Old Author <old@example.org>  Tue, 01 Dec 2026 01:00:00 +0000
"""

CONTROL = """Source: acl
XBS-Private-Deb-Source: Debian
XBS-Private-Debian-Version: 2.3.1-3
XBS-Private-Build-Config: autoconf,
 automake, libtool
XBS-Private-Compiler: gcc
XBS-Private-Lang: c
XBS-Private-Source-Origin: https://git.example/acl.git
XBS-Private-Source-Name: acl
XBS-Private-Repo-Host: git.example
XBS-Private-Repo-Path: org/team/app

Package: acl
XB-Private-Security-Function: no
XB-Private-Attack-Surface: yes

Package: libacl
xb-private-security-function: yes
XB-Private-Attack-Surface: yes
"""


def page(items, **headers):
    return Mock(status_code=200, headers=headers, json=lambda: items)


class InventoryTest(unittest.TestCase):
    def test_group(self):
        session = Mock(headers={})
        session.get.side_effect = [
            page([dict(id=3, archived=True, path_with_namespace="org/team/sub/old"),
                  dict(id=2, archived=False, path_with_namespace="org/team/sub/app",
                       web_url="https://git.example/org/team/sub/app")],
                 **{"X-Next-Page": "2"}),
            page([dict(id=1, path_with_namespace="org/team/app",
                       web_url="https://git.example/org/team/app", default_branch="main")]),
            page([{"name": "v2"}], **{"X-Next-Page": "2"}),
            page([{"name": "v1"}]),
            page([{}], **{"X-Total": "210"}),
            Mock(status_code=200, content=CHANGELOG.encode()),
            Mock(status_code=200, content=CONTROL.encode()),
            page({"license": {"name": "MIT License"},
                  "license_url": "https://git.example/org/team/app/-/blob/main/LICENSE"}),

            page([]),
            page([{}, {}], **{"X-Next-Page": "2"}),
            page([{}]),
            Mock(status_code=404),
            Mock(status_code=404),
            page({"license": None}),
        ]
        with self.assertLogs("gigasbom", level="INFO") as logs:
            bom = GitLab(session, {"url": "https://git.example/", "threads": 1}).inventory("org/team")
        self.assertIn("[2/2] org/team/sub/app", "\n".join(logs.output))
        calls = session.get.call_args_list
        self.assertTrue(calls[0].args[0].endswith("/api/v4/groups/org%2Fteam/projects"))
        self.assertEqual(calls[0].kwargs["params"]["include_subgroups"], "true")
        self.assertEqual(calls[0].kwargs["params"]["with_shared"], "false")
        for call in calls[:2]:
            self.assertEqual(call.kwargs["params"]["archived"], "false")
        self.assertFalse(any("/projects/3/" in call.args[0] for call in calls))
        self.assertEqual(calls[3].kwargs["params"]["page"], 2)
        self.assertEqual(calls[4].kwargs["params"]["scope"], "all")
        first, second = bom["components"]
        self.assertEqual(first["group"], "protego")
        self.assertEqual(second["group"], "protego")
        self.assertEqual(first["bom-ref"], "gitlab:git.example:1")
        self.assertEqual(first["purl"], "pkg:generic/protego/app@1%3A2.3.1-3%2Btest1")
        self.assertEqual(first["cpe"], r"cpe:2.3:a:crpt:app:1\:2.3.1-3\+test1:*:*:*:*:protego:*:*")
        self.assertEqual(first["swid"]["version"], first["version"])
        self.assertEqual(second["purl"], "pkg:generic/protego/app")
        self.assertNotIn("cpe", second)
        self.assertNotIn("version", second["swid"])
        self.assertEqual(second["swid"]["tagId"], "git.example/protego/2/app")
        self.assertEqual(bom["dependencies"][0]["dependsOn"],
                         [first["bom-ref"], second["bom-ref"]])
        props = [{p["name"]: p["value"] for p in c["properties"]} for c in (first, second)]
        self.assertEqual(json.loads(props[0]["gitlab:tags"]), ["v1", "v2"])
        self.assertEqual(props[0]["gitlab:merge_requests_count"], "210")
        self.assertEqual(props[1]["gitlab:merge_requests_count"], "3")
        self.assertEqual(props[1]["gitlab:tags"], "[]")
        self.assertEqual(props[1]["gitlab:default_branch"], "")

        self.assertTrue(calls[5].args[0].endswith("/repository/files/debian%2Fchangelog/raw"))
        self.assertTrue(calls[6].args[0].endswith("/repository/files/debian%2Fcontrol/raw"))
        for call in calls[5:7]:
            self.assertEqual(call.kwargs["params"]["ref"], "main")
        self.assertEqual(calls[7].kwargs["params"], {"license": "true"})
        self.assertEqual(first["version"], "1:2.3.1-3+test1")
        self.assertEqual(first["authors"], [{"name": "Иван Петров", "email": "ivan@example.org"}])
        self.assertEqual(first["licenses"][0]["license"]["name"], "MIT License")
        self.assertEqual(props[0]["debian:XB-Private-Security-Function"], "true")
        self.assertNotIn("licenses", second)
        self.assertNotIn("version", second)
        for key in (*FIELDS, "changelog:author", "changelog:version"):
            self.assertEqual(props[1]["debian:" + key], "file-not-found")

    def test_parallel_inventory(self):
        for config, count in [({}, 4), ({"threads": 2}, 2)]:
            with self.subTest(threads=count):
                client = GitLab(Mock(headers={"PRIVATE-TOKEN": "test"}),
                                {"url": "https://git.example", **config})
                projects = [{"id": i, "path_with_namespace": f"org/p{i}"}
                            for i in reversed(range(8))]
                client.pages = Mock(return_value=[(projects, None)])
                barrier = Barrier(count, timeout=5)
                sessions = {}

                def component(worker, project):
                    sessions[current_thread()] = worker.session
                    barrier.wait()
                    return {"bom-ref": str(project["id"]), "purl": str(project["id"])}

                with patch.object(GitLab, "component", component):
                    bom = client.inventory("org")
                self.assertEqual(len(set(sessions.values())), count)
                for session in sessions.values():
                    self.assertEqual(session.headers["PRIVATE-TOKEN"], "test")
                expected = [str(i) for i in range(8)]
                self.assertEqual([c["bom-ref"] for c in bom["components"]], expected)
                self.assertEqual(bom["dependencies"][0]["dependsOn"], expected)

    def test_invalid_threads(self):
        for value in (0, -1, True, 1.5, "4", None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "threads"):
                GitLab(Mock(), {"url": "https://git.example", "threads": value})

    def test_worker_error(self):
        client = GitLab(Mock(headers={}), {"url": "https://git.example"})
        projects = {i: {"path_with_namespace": f"org/p{i}"} for i in range(4)}
        with patch.object(GitLab, "component", side_effect=requests.HTTPError("403")):
            with self.assertRaisesRegex(requests.HTTPError, "403"):
                client.collect(projects)

    def test_identifiers(self):
        first = {"name": "openssl", "version": "3.0.9-1"}
        second = first.copy()
        identify(first, "git.crptech.ru", 12345, "protego", "crpt")
        identify(second, "git.crptech.ru", 67890, "protego", "crpt")
        self.assertEqual(first["purl"], "pkg:generic/protego/openssl@3.0.9-1")
        self.assertEqual(first["cpe"], "cpe:2.3:a:crpt:openssl:3.0.9-1:*:*:*:*:protego:*:*")
        self.assertEqual(first["swid"], {
            "tagId": "git.crptech.ru/protego/12345/openssl/3.0.9-1",
            "name": "openssl", "version": "3.0.9-1", "tagVersion": 1,
        })
        self.assertEqual(first["purl"], second["purl"])
        self.assertEqual(first["cpe"], second["cpe"])
        self.assertNotEqual(first["swid"]["tagId"], second["swid"]["tagId"])

    def test_control(self):
        fields = control_fields(CONTROL)
        self.assertNotIn("unknown", fields.values())
        self.assertEqual(fields["XBS-Private-Source-Origin"], "https://git.example/acl.git")
        self.assertEqual(fields["XBS-Private-Build-Config"], "autoconf, automake, libtool")
        self.assertNotIn("XB-Private-Attack-Surface:2", fields)
        self.assertEqual(set(control_fields("XB-Private-Attack-Surface:  ").values()), {"unknown"})

    def test_repository_flags(self):
        for field in ("XB-Private-Security-Function", "XB-Private-Attack-Surface"):
            for inputs, expected in [
                (["true", "false"], "true"), (["false", "true"], "true"),
                (["unknown", "TRUE", "no"], "true"), (["no", "1"], "true"),
                (["0", "false", "no"], "false"), (["", "false"], "unknown"),
                ([], "unknown"),
            ]:
                with self.subTest(field=field, inputs=inputs):
                    text = "\n\n".join(f"Package: p{i}\n{field}: {v}"
                                       for i, v in enumerate(inputs))
                    fields = control_fields(text)
                    self.assertEqual(fields[field], expected)
                    self.assertFalse(any(k.startswith(field + ":") for k in fields))

    def test_incomplete_entry(self):
        entry = changelog_fields("acl (2) unstable; urgency=low\n\n" + CHANGELOG)
        self.assertEqual(entry["changelog:version"], "2")
        self.assertEqual(entry["changelog:author"], "unknown")
        self.assertEqual(set(changelog_fields("").values()), {"unknown"})

    def test_forbidden_file_is_an_error(self):
        session = Mock()
        session.get.return_value.status_code = 403
        session.get.return_value.raise_for_status.side_effect = requests.HTTPError("Forbidden")
        with self.assertRaises(requests.HTTPError):
            GitLab(session, {"url": "https://git.example"}).debian_file(
                "/projects/123", "debian/control", "release/main"
            )

    @patch.dict(os.environ, GITLAB_TOKEN="dummy")
    @patch("requests.Session.get", side_effect=requests.HTTPError("403 Forbidden"))
    def test_api_error(self, get):
        with TemporaryDirectory() as directory:
            config = Path(directory) / "config.yaml"
            config.write_text(Path(__file__).with_name("config.yaml").read_text())
            with self.assertRaises(requests.HTTPError):
                export(config)


if __name__ == "__main__":
    unittest.main()
