import base64
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compare_hosts
import host_facts


def facts(**changes):
    base = {
        "revision": "abc", "release_present": True, "route_revisions": ["abc"], "t3_version": "1.0",
        "forge_accounts_present": True,
        "claims": {"~/.claude/settings.json": {"values": {'["a"]': "1"}, "items": {}, "blocks": {}}},
        "skills": {"~/.claude/skills": {"names": ["a", "b"]}},
    }
    return base | changes


class CompareTests(unittest.TestCase):
    names = ("here", "other")

    def test_identical_hosts_have_no_differences(self):
        self.assertEqual([], compare_hosts.compare(facts(), facts(), self.names))

    def test_each_kind_of_drift_is_reported(self):
        there = facts(revision="def", t3_version="2.0", forge_accounts_present=False,
                      claims={"~/.claude/settings.json": {"values": {'["a"]': "2"}, "items": {}, "blocks": {}}},
                      skills={"~/.claude/skills": {"names": ["a", "c"]}})
        text = "\n".join(compare_hosts.compare(facts(), there, self.names))
        for expected in ("revision", "t3_version", "forge_accounts_present",
                         'claims ~/.claude/settings.json values ["a"]: differs',
                         "only on here: b", "only on other: c"):
            self.assertIn(expected, text)

    def test_missing_file_on_one_side_is_reported(self):
        there = facts(claims={})
        self.assertIn("claims ~/.claude/settings.json: only on here",
                      compare_hosts.compare(facts(), there, self.names))

    def test_run_exits_one_on_a_difference_and_zero_otherwise(self):
        with patch.object(compare_hosts.host_facts, "collect", return_value=facts()), \
                contextlib.redirect_stdout(io.StringIO()):
            with patch.object(compare_hosts, "remote_facts", return_value=facts()):
                self.assertEqual(0, compare_hosts.run("other"))
            with patch.object(compare_hosts, "remote_facts", return_value=facts(revision="x")):
                self.assertEqual(1, compare_hosts.run("other"))


class HostArgumentTests(unittest.TestCase):
    def test_ssh_never_reads_the_host_as_an_option(self):
        from unittest.mock import MagicMock

        done = MagicMock(returncode=0, stdout="{}", stderr="")
        with patch.object(compare_hosts.subprocess, "run", return_value=done) as called:
            compare_hosts.remote_facts("-oProxyCommand=x")
        command = called.call_args.args[0]
        self.assertEqual(command[command.index("--") + 1], "-oProxyCommand=x")

    def test_the_remote_command_fits_cmd_exe(self):
        from unittest.mock import MagicMock

        done = MagicMock(returncode=0, stdout="{}", stderr="")
        with patch.object(compare_hosts.subprocess, "run", return_value=done) as called:
            compare_hosts.remote_facts("pc")
        self.assertLess(len(called.call_args.args[0][-1]), 8191)

    def test_the_selected_state_dir_is_read(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "installation.json").write_text(json.dumps({"revision": "elsewhere"}))
            self.assertEqual("elsewhere", host_facts.collect(state)["revision"])


class FileOwnershipTests(unittest.TestCase):
    names = ("here", "other")

    def test_a_deleted_managed_file_is_not_a_match(self):
        owned = {"$STATE/git-hooks/pre-push-guard": {"recorded": "file:755:abc", "live": "file:755:abc"}}
        gone = {"$STATE/git-hooks/pre-push-guard": {"recorded": "file:755:abc", "live": "missing"}}
        self.assertEqual([], compare_hosts.compare(facts(files=owned), facts(files=owned), self.names))
        text = "\n".join(compare_hosts.compare(facts(files=owned), facts(files=gone), self.names))
        self.assertIn("live", text)
        self.assertIn("on other the live file differs", text)

    def test_collect_hashes_whole_file_records_and_the_live_file(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"HOME": directory, "USERPROFILE": directory, "LOCALAPPDATA": directory}):
            state = host_facts.state_dir()
            state.mkdir(parents=True)
            guard = state / "guard"
            guard.write_bytes(b"#!/bin/sh\n")
            data = base64.b64encode(b"#!/bin/sh\n").decode()
            (state / "installation.json").write_text(json.dumps({"revision": "r1", "owned": {
                str(guard): {"current": {"kind": "file", "data": data, "mode": 0o644}}}}))
            guard.chmod(0o644)
            record = host_facts.collect()["files"]["$STATE/guard"]
            self.assertEqual(record["recorded"], record["live"])
            guard.write_text("tampered")
            record = host_facts.collect()["files"]["$STATE/guard"]
            self.assertNotEqual(record["recorded"], record["live"])
            guard.unlink()
            self.assertEqual("missing", host_facts.collect()["files"]["$STATE/guard"]["live"])


class NormalisationTests(unittest.TestCase):
    names = ("a", "b")

    def host(self, home: Path, state: Path, python: str, quote: str, extra: str = ""):
        state.mkdir(parents=True)
        command = f"{python} {quote}{state}/active/scripts/x.py{quote}"
        body = f"hook = {command}\n{home}/notes\n"
        claims = {"values": {"[\"mcp\"]": {"command": [python, "-y", extra]}},
                  "items": {"[\"hooks\"]": [{"command": command}]}, "blocks": {"# BEGIN": body}}
        (state / "installation.json").write_text(json.dumps({"revision": "r1", "owned": {
            str(home / ".codex" / "config.toml"): {"claims": claims}}}))
        with patch.object(Path, "home", return_value=home):
            return host_facts.collect(state)

    def pair(self, **second):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            one = self.host(root / "Users" / "me", root / "Users" / "me" / "Library" / "Application Support" / "h",
                            "/usr/local/bin/python3", "'")
            options = {"home": root / "home" / "me", "state": root / "home" / "me" / ".local" / "state" / "h",
                       "python": "/usr/bin/python3", "quote": ""} | second
            two = self.host(**options)
        return compare_hosts.compare(one, two, self.names)

    def test_hosts_differing_only_in_machine_values_match(self):
        self.assertEqual([], self.pair())

    def test_a_real_difference_is_still_reported(self):
        lines = self.pair(extra="--headless")
        self.assertTrue(any("claims ~/.codex/config.toml values" in line for line in lines), lines)


    def test_shell_quoted_paths_with_an_apostrophe_match(self):
        import shlex
        state, python = "/c/Users/Me's_PC/state", "/c/Users/Me's_PC/py/python.exe"
        command = shlex.join([python, f"{state}/active/scripts/hooks/guard.py"])
        for text in (command, json.dumps({"command": command})):
            normal = host_facts.normalise(text, state, "/c/Users/Me's_PC", python=python)
            self.assertIn("$PYTHON $STATE/active/scripts/hooks/guard.py", normal)
        powershell = "& '" + python.replace("'", "''") + "'"
        self.assertEqual("& $PYTHON", host_facts.normalise(powershell, state, "/c/Users/Me's_PC", python=python))


class FactsTests(unittest.TestCase):
    def test_collect_reads_an_install_and_normalises_machine_paths(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"HOME": directory, "USERPROFILE": directory, "LOCALAPPDATA": directory}):
            home = Path(directory)
            state = host_facts.state_dir()
            state.mkdir(parents=True)
            (home / ".claude" / "skills" / "one").mkdir(parents=True)
            (home / ".claude" / "skills" / "one" / "SKILL.md").write_text("x")
            (state / "installation.json").write_text(json.dumps({
                "revision": "r1", "root": str(state / "releases" / "r1"), "routes": {"a": {"revision": "r1"}},
                "owned": {str(home / ".claude" / "settings.json"): {
                    "claims": {"values": {"[\"k\"]": f"{home}/x"}, "items": {}, "blocks": {}}}}}))
            (state / "bindings.json").write_text(json.dumps({
                "routes": [{"skills": str(home / ".claude" / "skills")}]}))
            collected = host_facts.collect()
        self.assertEqual("r1", collected["revision"])
        self.assertFalse(collected["forge_accounts_present"])
        self.assertEqual(["one"], collected["skills"]["~/.claude/skills"]["names"])
        self.assertIn("~/.claude/settings.json", collected["claims"])
        self.assertEqual({'["k"]': '"~/x"'}, collected["claims"]["~/.claude/settings.json"]["values"])


if __name__ == "__main__":
    unittest.main()
