import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests

from gigasbom import GitLab, export


def page(items, **headers):
    return Mock(status_code=200, headers=headers, json=lambda: items)


class InventoryTest(unittest.TestCase):
    def test_group(self):
        session = Mock(headers={})
        session.get.side_effect = [
            page([dict(id=2, path_with_namespace="org/team/sub/app",
                       web_url="https://git.example/org/team/sub/app")],
                 **{"X-Next-Page": "2"}),
            page([dict(id=1, path_with_namespace="org/team/app",
                       web_url="https://git.example/org/team/app", default_branch="main")]),
            page([{"name": "v2"}], **{"X-Next-Page": "2"}),
            page([{"name": "v1"}]),
            page([{}], **{"X-Total": "210"}),
            page([]),
            page([{}, {}], **{"X-Next-Page": "2"}),
            page([{}]),
        ]
        bom = GitLab(session, {"url": "https://git.example/gitlab/"}).inventory("org/team")
        calls = session.get.call_args_list
        self.assertTrue(calls[0].args[0].endswith("/gitlab/api/v4/groups/org%2Fteam/projects"))
        self.assertEqual(calls[0].kwargs["params"]["include_subgroups"], "true")
        self.assertEqual(calls[0].kwargs["params"]["with_shared"], "false")
        self.assertEqual(calls[3].kwargs["params"]["page"], 2)
        self.assertEqual(calls[4].kwargs["params"]["scope"], "all")
        first, second = bom["components"]
        self.assertEqual(second["group"], "org/team/sub")
        self.assertEqual(bom["dependencies"][0]["dependsOn"],
                         [first["bom-ref"], second["bom-ref"]])
        props = [{p["name"]: p["value"] for p in c["properties"]} for c in (first, second)]
        self.assertEqual(json.loads(props[0]["gitlab:tags"]), ["v1", "v2"])
        self.assertEqual(props[0]["gitlab:merge_requests_count"], "210")
        self.assertEqual(props[1]["gitlab:merge_requests_count"], "3")
        self.assertEqual(props[1]["gitlab:tags"], "[]")
        self.assertEqual(props[1]["gitlab:default_branch"], "")

    @patch.dict(os.environ, GITLAB_TOKEN="dummy")
    @patch("requests.Session.get", side_effect=requests.HTTPError("403 Forbidden"))
    def test_failure_preserves_output(self, get):
        with TemporaryDirectory() as directory:
            config = Path(directory) / "config.yaml"
            config.write_text(Path(__file__).with_name("config.yaml").read_text())
            output = config.with_name("repositories.cdx.json")
            output.write_text("previous")
            with self.assertRaises(requests.HTTPError):
                export(config)
            self.assertEqual(output.read_text(), "previous")


if __name__ == "__main__":
    unittest.main()
