import base64
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import harness
import transactions as tx


def file_state(content):
    return {"kind": "file", "data": base64.b64encode(content).decode(), "mode": 0o644}


class TransactionTests(unittest.TestCase):
    def test_link_receipt_matches_written_directory_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "skill"
            target.mkdir()
            dest = root / "visible"
            mutation = SimpleNamespace(link=target)
            expected = tx.desired(mutation, tx.snapshot(dest))
            tx.write(dest, expected)
            self.assertEqual(tx.snapshot(dest), expected)

    def test_an_unchanged_owned_file_gets_its_consumer_routes_refreshed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "hook"
            state = root / "state"
            state.mkdir()
            both = SimpleNamespace(path=target, content=b"guard\n", link=None, mode=0o644, routes=("a", "b"))
            changes = tx.differences([both], {})
            record = tx.history({}, changes, checkout=str(root), revision="abc", root=root, routes={})
            tx.commit(state, changes, record)
            only_a = SimpleNamespace(path=target, content=b"guard\n", link=None, mode=0o644, routes=("a",))
            changes = tx.differences([only_a], record["owned"])
            self.assertEqual(changes[str(target)]["routes"], ["a"])
            record = tx.history(record, changes, checkout=str(root), revision="abd", root=root, routes={})
            tx.commit(state, changes, record)
            self.assertEqual(record["owned"][str(target)]["routes"], ["a"])
            self.assertEqual(record["owned"][str(target)]["before"], {"kind": "missing"})
            self.assertEqual(tx.differences([only_a], record["owned"]), {})

    def test_apply_repeat_restore_and_preserve_divergence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "user.md"
            state = root / "state"
            state.mkdir()
            target.write_bytes(b"personal\n")
            mutation = SimpleNamespace(path=target, content=b"personal\nmanaged\n",
                                       link=None, mode=None, routes=("codex",))
            changes = tx.differences([mutation], {})
            record = tx.history({}, changes, checkout=str(root), revision="abc",
                                root=root, routes={"codex": {"root": str(root)}})
            tx.commit(state, changes, record)
            self.assertEqual(target.read_bytes(), mutation.content)
            self.assertEqual(tx.differences([mutation], record["owned"]), {})
            target.write_bytes(b"user correction")
            with self.assertRaises(tx.Conflict):
                tx.restore(state, record)
            self.assertEqual(target.read_bytes(), b"user correction")
            target.write_bytes(mutation.content)
            tx.restore(state, record)
            self.assertEqual(target.read_bytes(), b"personal\n")

    def test_shared_file_records_claims_and_owned_file_refuses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings, package = root / "settings.json", root / "SKILL.md"
            state = root / "state"
            state.mkdir()
            settings.write_bytes(b'{"theme": "dark"}\n')
            claims = {"values": {'["managed"]': 1}, "items": {}, "blocks": {}, "released": []}
            shared = SimpleNamespace(path=settings, content=b'{"theme": "dark", "managed": 1}\n', link=None,
                                     mode=None, routes=("claude",), basis=b'{"theme": "dark"}\n',
                                     claims=claims, fmt="json")
            owned = SimpleNamespace(path=package, content=b"guide\n", link=None, mode=None,
                                    routes=("claude",), basis=None, claims=None, fmt=None)
            changes = tx.differences([shared, owned], {})
            record = tx.history({}, changes, checkout=str(root), revision="abc",
                                root=root, routes={"claude": {"root": str(root)}})
            tx.commit(state, changes, record)
            self.assertEqual(record["owned"][str(settings)],
                             {"routes": ["claude"], "format": "json", "claims": claims})
            settings.write_bytes(b'{"theme": "light", "managed": 1}\n')
            stale = SimpleNamespace(**{**vars(shared), "basis": b'{"theme": "dark", "managed": 1}\n'})
            with self.assertRaises(tx.Conflict):
                tx.differences([stale, owned], record["owned"])
            fresh = SimpleNamespace(**{**vars(shared), "content": b'{"theme": "light", "managed": 2}\n',
                                       "basis": b'{"theme": "light", "managed": 1}\n'})
            changes = tx.differences([fresh, owned], record["owned"])
            self.assertEqual(set(changes), {str(settings)})
            package.write_bytes(b"user edit\n")
            with self.assertRaises(tx.Conflict):
                tx.differences([fresh, owned], record["owned"])

    def test_interrupted_update_recovers_only_owned_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            state.mkdir()
            changed = root / "managed"
            independent = root / "independent"
            changed.write_bytes(b"new")
            changed.chmod(0o644)
            independent.write_bytes(b"unrelated")
            changes = {str(changed): {"before": file_state(b"old"), "current": file_state(b"new")}}
            tx.save_json(state / "pending.json", {"changes": changes, "result": {"revision": "next"}})
            self.assertTrue(tx.recover(state))
            self.assertEqual(changed.read_bytes(), b"old")
            self.assertEqual(independent.read_bytes(), b"unrelated")
            self.assertFalse(tx.recover(state))

    def test_interrupted_update_rejects_intervening_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            state.mkdir()
            target = root / "managed"
            target.write_bytes(b"user")
            changes = {str(target): {"before": file_state(b"old"), "current": file_state(b"new")}}
            tx.save_json(state / "pending.json", {"changes": changes, "result": {}})
            with self.assertRaises(tx.Conflict):
                tx.recover(state)
            self.assertEqual(target.read_bytes(), b"user")


class LivePaths(unittest.TestCase):
    def test_licence_files_ship_with_releases(self):
        self.assertIn("LICENSE", harness.LIVE_PATHS)
        self.assertIn("THIRD_PARTY_NOTICES.md", harness.LIVE_PATHS)


if __name__ == "__main__":
    unittest.main()
