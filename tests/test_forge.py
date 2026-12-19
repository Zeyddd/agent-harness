import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import forge


def result(stdout: bytes, stderr: bytes = b"", code: int = 0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class ForgeTests(unittest.TestCase):
    def test_explicit_or_host_local_project_must_choose_one_account(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "forge-accounts.json").write_text(json.dumps({
                "projects": {"example": {"client": "glab", "host": "gitlab.example.org", "account": "owner"}}
            }))
            self.assertEqual(forge.selected_account(state, "example", None, None, None),
                             ("glab", "gitlab.example.org", "owner"))
            with self.assertRaisesRegex(forge.ForgeError, "choose a local project binding"):
                forge.selected_account(state, "example", "gh", "github.com", "another")
            with self.assertRaisesRegex(forge.ForgeError, "no valid local binding"):
                forge.selected_account(state, "unknown", None, None, None)
            with self.assertRaisesRegex(forge.ForgeError, "bare hostname"):
                forge.selected_account(state, None, "gh", "https://example.org", "owner")

    def test_api_arguments_refuse_host_override_debug_and_credential_reads(self):
        for supplied in (
            ["https://elsewhere.example/user"], ["https%3A%2F%2Felsewhere.example/user"],
            ["//elsewhere.example/user"], ["user", "--hostname", "elsewhere.example"],
            ["user", "--header", "Authorization: copied"],
            ["user", "--template", "{{ env }}"], ["user", "--debug"],
            ["user", "--field", "item=@/proc/self/environ"],
            ["user", "--input", "/proc/self/environ"],
            [], ["--paginate"], ["user", "repos/team/other"], ["user", "--jq"],
        ):
            with self.subTest(supplied=supplied), self.assertRaises(forge.ForgeError):
                forge.api_arguments(supplied)
        self.assertEqual(forge.api_arguments(
            ["--", "/projects/team%2Frepo?q=%23x", "-X=patch", "--input", "-"],
        ), ["projects/team%2Frepo?q=%23x", "--method", "PATCH", "--input", "-"])
        with self.assertRaisesRegex(forge.ForgeError, "supported: .*--paginate"):
            forge.api_arguments(["user", "--debug"])

    def test_api_arguments_accept_flags_before_endpoint(self):
        self.assertEqual(
            forge.api_arguments(["-X", "POST", "repos/team/project/forks", "--paginate"]),
            ["repos/team/project/forks", "--method", "POST", "--paginate"],
        )
        with self.assertRaises(forge.ForgeError):
            forge.api_arguments(["user", "--jq", ".id"])
        with self.assertRaises(forge.ForgeError) as refused:
            forge.api_arguments(["user", "-HAuthorization: Bearer fixture-secret"])
        self.assertNotIn("fixture-secret", str(refused.exception))

    def test_github_selects_native_account_without_exposing_credential(self):
        secret = b"fixture-selected-token"
        stdout, stderr = io.StringIO(), io.StringIO()
        fixtures = [
            result(secret + b"\n", secret),
            result(b'{"login":"account-a"}'),
            result(b"body " + secret, b"error " + secret, 9),
        ]
        ambient = {"GH_TOKEN": "ambient-gh", "GITLAB_TOKEN": "ambient-glab", "GH_HOST": "ambient.example",
                   "GH_DEBUG": "api", "GLAB_DEBUG_HTTP": "1", "GODEBUG": "http2debug=2"}
        with (
            patch.dict(os.environ, ambient),
            patch.object(forge.shutil, "which", return_value="/fake/gh"),
            patch.object(forge, "_run", side_effect=fixtures) as run,
            contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr),
        ):
            code = forge.run_request("gh", "github.com", "Account-A", ["repos/team/project"])
        self.assertEqual(code, 9)
        retrieve, check, request = run.call_args_list
        self.assertEqual(retrieve.args[1], ["auth", "token", "--hostname", "github.com", "--user",
                                           "Account-A", "--no-refresh"])
        self.assertTrue(all(key not in retrieve.args[2] for key in ambient))
        self.assertEqual(check.args[2], request.args[2])
        self.assertEqual(check.args[2]["GH_TOKEN"], secret.decode())
        self.assertEqual(check.kwargs["cwd"], check.args[2]["GH_CONFIG_DIR"])
        self.assertEqual(check.args[1], ["api", "--hostname", "github.com", "user"])
        self.assertEqual(request.args[1], ["api", "--hostname", "github.com", "repos/team/project"])
        self.assertEqual(stdout.getvalue(), "body [redacted]")
        self.assertEqual(stderr.getvalue(), "error [redacted]")

    def test_gitlab_mismatched_identity_never_runs_requested_api_action(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        fixtures = [
            result(b"fixture-gitlab-token\n"),
            result(b'{"username":"different-user"}', b"fixture-gitlab-token"),
        ]
        with (
            patch.object(forge.shutil, "which", return_value="/fake/glab"),
            patch.object(forge, "_run", side_effect=fixtures) as run,
            contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr),
            self.assertRaisesRegex(forge.ForgeError, "could not verify selected-user"),
        ):
            forge.run_request("glab", "gitlab.example.org", "selected-user", ["projects/123"])
        self.assertEqual(run.call_count, 2)
        retrieve, check = run.call_args_list
        self.assertEqual(retrieve.args[1], ["config", "get", "token", "--global", "--host", "gitlab.example.org"])
        self.assertEqual(check.args[2]["GITLAB_TOKEN"], "fixture-gitlab-token")
        self.assertEqual(check.args[2]["GITLAB_HOST"], "gitlab.example.org")
        self.assertEqual(check.args[2]["GITLAB_API_HOST"], "gitlab.example.org")
        self.assertEqual(check.args[2]["GLAB_API_PROTOCOL"], "https")
        self.assertEqual(check.args[2]["GLAB_SKIP_TLS_VERIFY"], "false")
        self.assertEqual(check.args[1], ["api", "--hostname", "gitlab.example.org", "user"])
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), "")

    def test_unavailable_credential_stops_before_network_request(self):
        with (
            patch.object(forge.shutil, "which", return_value="/fake/gh"),
            patch.object(forge, "_run", return_value=result(b"", b"native diagnostics", 1)) as run,
            self.assertRaisesRegex(forge.ForgeError, "no usable stored credential"),
        ):
            forge.run_request("gh", "github.com", "chosen-user", ["repos/team/project"])
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
