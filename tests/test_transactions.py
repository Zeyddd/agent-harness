import base64
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import harness
import transactions as tx
import verify_install


def file_state(content):
    return {"kind": "file", "data": base64.b64encode(content).decode(), "mode": 0o644}


def reverse_changes(changes):
    return {
        path: {"before": change["current"], "current": change["before"],
               "routes": change.get("routes", [])}
        for path, change in reversed(list(changes.items()))
        if change["before"] != change["current"]
    }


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

    def test_interrupted_same_revision_repair_rolls_back_and_committed_tx_keeps_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            state.mkdir()
            first = root / "first.txt"
            second = root / "second.txt"
            first.write_bytes(b"before-1\n")
            second.write_bytes(b"before-2\n")
            record = {"revision": "r1", "owned": {}}
            tx.save_json(state / "installation.json", record)
            changes = {
                str(first): {"before": file_state(b"before-1\n"), "current": file_state(b"after-1\n"), "routes": ["a"]},
                str(second): {"before": file_state(b"before-2\n"), "current": file_state(b"after-2\n"), "routes": ["a"]},
            }
            real_write = tx.write

            def fail_on_second(path, value, *args, **kwargs):
                if Path(path) == second:
                    raise OSError("permission denied on second file")
                return real_write(path, value, *args, **kwargs)

            with patch.object(tx, "write", side_effect=fail_on_second):
                with self.assertRaises(OSError):
                    tx.commit(state, changes, record)

            self.assertEqual(first.read_bytes(), b"before-1\n")
            self.assertEqual(second.read_bytes(), b"before-2\n")
            self.assertFalse((state / "pending.json").exists())

            # If installation.json was written for this tx before pending.json was unlinked, recovery keeps it.
            real_unlink = Path.unlink
            class SimulatedStop(BaseException):
                pass

            def stop_on_journal_unlink(self_path, *args, **kwargs):
                if self_path == state / "pending.json":
                    raise SimulatedStop("stopped before unlink")
                return real_unlink(self_path, *args, **kwargs)

            with patch.object(Path, "unlink", new=stop_on_journal_unlink):
                with self.assertRaises(SimulatedStop):
                    tx.commit(state, changes, record)

            self.assertTrue((state / "pending.json").exists())
            self.assertTrue(tx.recover(state))
            self.assertEqual(first.read_bytes(), b"after-1\n")
            self.assertEqual(second.read_bytes(), b"after-2\n")
            self.assertFalse((state / "pending.json").exists())

            # A legacy pending journal without tx_id in result still recovers via result equality.
            first.write_bytes(b"after-1\n")
            second.write_bytes(b"before-2\n")
            tx.save_json(state / "pending.json", {
                "changes": changes,
                "result": {"revision": "r2", "owned": {}},
            })
            self.assertTrue(tx.recover(state))
            self.assertEqual(first.read_bytes(), b"before-1\n")
            self.assertEqual(second.read_bytes(), b"before-2\n")
            self.assertFalse((state / "pending.json").exists())

    def test_apply_repeat_and_preserve_divergence(self):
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
                tx.differences([mutation], record["owned"])
            self.assertEqual(target.read_bytes(), b"user correction")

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

    def test_windows_link_swap_renames_aside_and_recovers_missing_path(self):
        class SimulatedStop(BaseException):
            pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            state.mkdir()
            r1, r2 = root / "r1", root / "r2"
            r1.mkdir()
            r2.mkdir()
            active = state / "active"
            tx._create_link(active, r1)
            tx_id = "abc123def456"
            aside = tx._aside_path(active, tx_id)
            changes = {str(active): {
                "before": {"kind": "link", "target": str(r1)},
                "current": {"kind": "link", "target": str(r2)},
                "routes": ["codex"],
            }}
            tx.save_json(state / "installation.json", {"revision": "r1"})

            real_replace = tx.os.replace
            def stop_before_placing_active(src, dst):
                if Path(dst) == active:
                    raise SimulatedStop("stopped after rename aside")
                return real_replace(src, dst)

            with patch.object(tx, "_is_windows", return_value=True), \
                 patch.object(tx.secrets, "token_hex", return_value=tx_id), \
                 patch.object(tx.os, "replace", side_effect=stop_before_placing_active):
                with self.assertRaises(SimulatedStop):
                    tx.commit(state, changes, {"revision": "r2"})

            self.assertFalse(active.exists() or tx.is_link(active))
            self.assertTrue(tx.is_link(aside))
            self.assertEqual(tx.snapshot(aside), {"kind": "link", "target": str(r1)})

            self.assertTrue(tx.recover(state))
            self.assertEqual(tx.snapshot(active), {"kind": "link", "target": str(r1)})
            self.assertFalse(aside.exists() or tx.is_link(aside))
            self.assertFalse((state / "pending.json").exists())

    def test_windows_link_swap_recovers_when_stopped_before_aside_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            state.mkdir()
            r1, r2 = root / "r1", root / "r2"
            r1.mkdir()
            r2.mkdir()
            active = state / "active"
            tx_id = "abc123def456"
            aside = tx._aside_path(active, tx_id)
            tx._create_link(active, r2)
            tx._create_link(aside, r1)
            changes = {str(active): {
                "before": {"kind": "link", "target": str(r1)},
                "current": {"kind": "link", "target": str(r2)},
                "routes": ["codex"],
            }}
            tx.save_json(state / "pending.json", {
                "tx_id": tx_id,
                "backups": {str(active): str(aside)},
                "changes": changes,
                "result": {"revision": "r2"},
            })

            self.assertTrue(tx.recover(state))
            self.assertEqual(tx.snapshot(active), {"kind": "link", "target": str(r1)})
            self.assertFalse(aside.exists() or tx.is_link(aside))

    def test_windows_link_swap_recovery_rejects_conflicting_edit_with_aside(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            state.mkdir()
            r1, r2, rogue = root / "r1", root / "r2", root / "rogue"
            for folder in (r1, r2, rogue):
                folder.mkdir()
            active = state / "active"
            tx_id = "abc123def456"
            aside = tx._aside_path(active, tx_id)
            tx._create_link(active, rogue)
            tx._create_link(aside, r1)
            changes = {str(active): {
                "before": {"kind": "link", "target": str(r1)},
                "current": {"kind": "link", "target": str(r2)},
                "routes": ["codex"],
            }}
            tx.save_json(state / "pending.json", {
                "tx_id": tx_id,
                "backups": {str(active): str(aside)},
                "changes": changes,
                "result": {"revision": "r2"},
            })

            with self.assertRaises(tx.Conflict):
                tx.recover(state)
            self.assertEqual(tx.snapshot(active), {"kind": "link", "target": str(rogue)})
            self.assertEqual(tx.snapshot(aside), {"kind": "link", "target": str(r1)})

    def test_copy_dir_converts_to_link_and_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            release = state / "releases" / "r1"
            (release / "skills" / "alpha").mkdir(parents=True)
            (release / "skills" / "alpha" / "SKILL.md").write_bytes(b"release skill\n")
            skills = root / "skills"
            skill_dir = skills / "alpha"
            (skill_dir / "sub").mkdir(parents=True)
            skill_md = skill_dir / "SKILL.md"
            helper = skill_dir / "sub" / "helper.txt"
            skill_md.write_bytes(b"copy skill\n")
            helper.write_bytes(b"helper\n")
            previous = {
                str(skill_md): {"before": {"kind": "missing"}, "current": tx.snapshot(skill_md), "routes": ["codex"]},
                str(helper): {"before": {"kind": "missing"}, "current": tx.snapshot(helper), "routes": ["codex"]},
            }
            active = state / "active"
            mutations = [
                SimpleNamespace(path=active, content=None, link=release, mode=None, routes=("codex",)),
                SimpleNamespace(path=skill_dir, content=None, link=active / "skills" / "alpha", mode=None, routes=("codex",)),
            ]
            changes = tx.differences(mutations, previous)
            self.assertEqual(list(changes), [str(active), str(skill_md), str(helper), str(skill_dir)])
            record = tx.history({"owned": previous}, changes, checkout=str(root), revision="r1", root=release, routes={})
            tx.commit(state, changes, record)
            self.assertTrue(tx.is_link(skill_dir))
            self.assertEqual((skill_dir / "SKILL.md").read_bytes(), b"release skill\n")
            self.assertEqual(set(record["owned"]), {str(active), str(skill_dir)})

            # Simulate recovery after the junction is in place while child files sit behind it.
            tx.save_json(state / "pending.json", {"changes": changes, "result": {"revision": "other"}})
            self.assertTrue(tx.recover(state))
            self.assertFalse(tx.is_link(skill_dir))
            self.assertEqual(skill_md.read_bytes(), b"copy skill\n")
            self.assertEqual(helper.read_bytes(), b"helper\n")
            self.assertEqual((release / "skills" / "alpha" / "SKILL.md").read_bytes(), b"release skill\n")

    def test_interrupted_reverse_after_copy_to_link_migration_recovers(self):
        class SimulatedStop(BaseException):
            pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            release = state / "releases" / "r1"
            (release / "skills" / "alpha").mkdir(parents=True)
            (release / "skills" / "alpha" / "SKILL.md").write_bytes(b"release skill\n")
            skill_dir = root / "skills" / "alpha"
            (skill_dir / "sub").mkdir(parents=True)
            skill_md = skill_dir / "SKILL.md"
            helper = skill_dir / "sub" / "helper.txt"
            skill_md.write_bytes(b"copy skill\n")
            helper.write_bytes(b"helper\n")
            previous = {
                str(skill_md): {"before": {"kind": "missing"}, "current": tx.snapshot(skill_md), "routes": ["codex"]},
                str(helper): {"before": {"kind": "missing"}, "current": tx.snapshot(helper), "routes": ["codex"]},
            }
            active = state / "active"
            mutations = [
                SimpleNamespace(path=active, content=None, link=release, mode=None, routes=("codex",)),
                SimpleNamespace(path=skill_dir, content=None, link=active / "skills" / "alpha", mode=None, routes=("codex",)),
            ]
            changes = tx.differences(mutations, previous)
            record = tx.history({"owned": previous}, changes, checkout=str(root), revision="r1", root=release, routes={})
            tx.commit(state, changes, record)

            # Stop restore after the first copied file is recreated.
            real_write = tx.write
            written = []

            def stop_after_first_file(path, value, *args, **kwargs):
                real_write(path, value, *args, **kwargs)
                if Path(path) in (skill_md, helper):
                    written.append(Path(path))
                    raise SimulatedStop("stopped mid-restore")

            undone = reverse_changes(changes)
            with patch.object(tx, "write", side_effect=stop_after_first_file):
                with self.assertRaises(SimulatedStop):
                    tx.commit(state, undone, {"revision": "r0"})

            self.assertEqual(len(written), 1)
            self.assertFalse(tx.is_link(skill_dir))
            self.assertTrue((state / "pending.json").exists())

            self.assertTrue(tx.recover(state))
            self.assertTrue(tx.is_link(skill_dir))
            self.assertEqual((skill_dir / "SKILL.md").read_bytes(), b"release skill\n")
            self.assertEqual((release / "skills" / "alpha" / "SKILL.md").read_bytes(), b"release skill\n")
            self.assertFalse((state / "pending.json").exists())

            # Stop reverse commit before removing the link; recovery must not touch release files.
            def stop_before_link_removal(path, value, *args, **kwargs):
                if Path(path) == skill_dir:
                    raise SimulatedStop("stopped before removing link")
                return real_write(path, value, *args, **kwargs)

            with patch.object(tx, "write", side_effect=stop_before_link_removal):
                with self.assertRaises(SimulatedStop):
                    tx.commit(state, undone, {"revision": "r0"})

            self.assertTrue(tx.recover(state))
            self.assertTrue(tx.is_link(skill_dir))
            self.assertEqual((release / "skills" / "alpha" / "SKILL.md").read_bytes(), b"release skill\n")

            # Stop recovery itself after deleting the recreated file (leaving empty sub/).
            with patch.object(tx, "write", side_effect=stop_after_first_file):
                with self.assertRaises(SimulatedStop):
                    tx.commit(state, undone, {"revision": "r0"})

            def stop_after_child_delete(path, value, *args, **kwargs):
                real_write(path, value, *args, **kwargs)
                if Path(path) in (skill_md, helper) and value["kind"] == "missing":
                    raise SimulatedStop("stopped mid-recovery")

            with patch.object(tx, "write", side_effect=stop_after_child_delete):
                with self.assertRaises(SimulatedStop):
                    tx.recover(state)

            self.assertTrue(tx.recover(state))
            self.assertTrue(tx.is_link(skill_dir))
            self.assertEqual((release / "skills" / "alpha" / "SKILL.md").read_bytes(), b"release skill\n")

    def test_interrupting_recovery_of_windows_link_swap_still_recovers(self):
        class SimulatedStop(BaseException):
            pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            state.mkdir()
            r1, r2 = root / "r1", root / "r2"
            r1.mkdir()
            r2.mkdir()
            active = state / "active"
            tx._create_link(active, r1)
            changes = {str(active): {
                "before": {"kind": "link", "target": str(r1)},
                "current": {"kind": "link", "target": str(r2)},
                "routes": ["codex"],
            }}
            tx.save_json(state / "installation.json", {"revision": "r1"})

            # Simulate an update that switched active -> r2 and stopped before updating installation.json.
            with patch.object(tx, "_is_windows", return_value=True):
                tx.write(active, changes[str(active)]["current"])
            tx.save_json(state / "pending.json", {"changes": changes, "result": {"revision": "r2"}})

            real_replace = tx.os.replace
            def stop_after_rename_aside(src, dst):
                if Path(dst) == active:
                    raise SimulatedStop("stopped during recovery swap")
                return real_replace(src, dst)

            with patch.object(tx, "_is_windows", return_value=True), \
                 patch.object(tx.os, "replace", side_effect=stop_after_rename_aside):
                with self.assertRaises(SimulatedStop):
                    tx.recover(state)

            self.assertFalse(active.exists() or tx.is_link(active))
            with patch.object(tx, "_is_windows", return_value=True):
                self.assertTrue(tx.recover(state))
            self.assertEqual(tx.snapshot(active), {"kind": "link", "target": str(r1)})
            self.assertFalse((state / "pending.json").exists())

            # Also handle interruption right after restoring before and before removing the reverse backup.
            tx_id = "rev123def456"
            aside = tx._aside_path(active, tx_id)
            tx._create_link(aside, r2)
            tx.save_json(state / "pending.json", {
                "tx_id": tx_id,
                "backups": {str(active): str(aside)},
                "changes": changes,
                "result": {"revision": "r2"},
            })
            with patch.object(tx, "_is_windows", return_value=True):
                self.assertTrue(tx.recover(state))
            self.assertEqual(tx.snapshot(active), {"kind": "link", "target": str(r1)})
            self.assertFalse(aside.exists() or tx.is_link(aside))

    def test_refused_swap_preserves_existing_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            state.mkdir()
            r1, r2 = root / "r1", root / "r2"
            r1.mkdir()
            r2.mkdir()
            active = state / "active"
            tx._create_link(active, r1)
            legacy_backup = active.with_name(f".{active.name}.harness-old")
            tx._create_link(legacy_backup, r1)
            changes = {str(active): {
                "before": {"kind": "link", "target": str(r1)},
                "current": {"kind": "link", "target": str(r2)},
                "routes": ["codex"],
            }}
            tx.save_json(state / "installation.json", {"revision": "r1"})

            # Legacy backup name does not block the transaction and is not deleted.
            with patch.object(tx, "_is_windows", return_value=True):
                tx.commit(state, changes, {"revision": "r2"})
            self.assertEqual(tx.snapshot(active), {"kind": "link", "target": str(r2)})
            self.assertTrue(tx.is_link(legacy_backup))
            self.assertEqual(tx.snapshot(legacy_backup), {"kind": "link", "target": str(r1)})

            # A collision with the transaction's own backup path refuses before writing pending.json.
            changes_back = {str(active): {
                "before": {"kind": "link", "target": str(r2)},
                "current": {"kind": "link", "target": str(r1)},
                "routes": ["codex"],
            }}
            tx._remove_entry(legacy_backup)
            tx._create_link(legacy_backup, r2)
            with patch.object(tx, "_is_windows", return_value=True), \
                 patch.object(tx, "_aside_path", return_value=legacy_backup):
                with self.assertRaises(tx.Conflict):
                    tx.commit(state, changes_back, {"revision": "r1"})
            self.assertFalse((state / "pending.json").exists())
            self.assertTrue(tx.is_link(legacy_backup))
            self.assertEqual(tx.snapshot(legacy_backup), {"kind": "link", "target": str(r2)})
            self.assertEqual(tx.snapshot(active), {"kind": "link", "target": str(r2)})

            # Even if a journal-recorded backup unexpectedly matches before while live is still before,
            # recovery must refuse and leave the backup untouched.
            tx_id = "race123def45"
            tx.save_json(state / "pending.json", {
                "tx_id": tx_id,
                "backups": {str(active): str(legacy_backup)},
                "changes": changes_back,
                "result": {"revision": "r1"},
            })
            with self.assertRaises(tx.Conflict):
                tx.recover(state)
            self.assertTrue(tx.is_link(legacy_backup))
            self.assertEqual(tx.snapshot(legacy_backup), {"kind": "link", "target": str(r2)})
            (state / "pending.json").unlink()

            # Ordinary file recovery ignores leftover .harness-old files beside it.
            plain = root / "config.txt"
            plain_backup = plain.with_name(f".{plain.name}.harness-old")
            plain.write_bytes(b"new")
            plain_backup.write_bytes(b"old")
            tx.save_json(state / "pending.json", {
                "changes": {str(plain): {"before": file_state(b"old"), "current": file_state(b"new")}},
                "result": {"revision": "next"},
            })
            self.assertTrue(tx.recover(state))
            self.assertEqual(plain.read_bytes(), b"old")
            self.assertEqual(plain_backup.read_bytes(), b"old")

    def test_copy_dir_conversion_removes_a_leftover_empty_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            release = root / "releases" / "r1"
            (release / "skills" / "alpha").mkdir(parents=True)
            (release / "skills" / "alpha" / "SKILL.md").write_bytes(b"release skill\n")
            skill_dir = root / "skills" / "alpha"
            skill_dir.mkdir(parents=True)
            skill_md = skill_dir / "SKILL.md"
            skill_md.write_bytes(b"copy skill\n")
            personal_dir = skill_dir / "personal"
            personal_dir.mkdir()
            previous = {
                str(skill_md): {"before": {"kind": "missing"}, "current": tx.snapshot(skill_md), "routes": ["codex"]},
            }
            mutations = [
                SimpleNamespace(path=skill_dir, content=None, link=release / "skills" / "alpha", mode=None, routes=("codex",)),
            ]
            changes = tx.differences(mutations, previous)
            self.assertEqual(changes[str(skill_dir)]["current"]["kind"], "link")
            self.assertIn(str(skill_md), changes)

    def test_copy_dir_conversion_refuses_edited_and_unowned_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            release = state / "releases" / "r1"
            (release / "skills" / "alpha").mkdir(parents=True)
            (release / "skills" / "alpha" / "SKILL.md").write_bytes(b"release skill\n")
            skill_dir = root / "skills" / "alpha"
            skill_dir.mkdir(parents=True)
            skill_md = skill_dir / "SKILL.md"
            skill_md.write_bytes(b"copy skill\n")
            previous = {
                str(skill_md): {"before": {"kind": "missing"}, "current": tx.snapshot(skill_md), "routes": ["codex"]},
            }
            mutations = [
                SimpleNamespace(path=skill_dir, content=None, link=release / "skills" / "alpha", mode=None, routes=("codex",)),
            ]
            skill_md.write_bytes(b"user edit\n")
            with self.assertRaisesRegex(tx.Conflict, "Managed file changed"):
                tx.differences(mutations, previous)
            self.assertEqual(skill_md.read_bytes(), b"user edit\n")

            skill_md.write_bytes(b"copy skill\n")
            extra = skill_dir / "notes.md"
            extra.write_bytes(b"mine\n")
            with self.assertRaisesRegex(tx.Conflict, "Expected a file or link"):
                tx.differences(mutations, previous)
            self.assertEqual(extra.read_bytes(), b"mine\n")

    def test_staging_left_mid_junction_creation_is_cleaned_but_user_content_is_not(self):
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory) / ".harness-tx"
            (stage / "entry").mkdir(parents=True)
            tx._remove_staging_dir(stage)
            self.assertFalse(stage.exists())
            (stage / "entry").mkdir(parents=True)
            (stage / "entry" / "mine.txt").write_text("keep")
            with self.assertRaises(tx.Conflict):
                tx._remove_staging_dir(stage)
            self.assertTrue((stage / "entry" / "mine.txt").exists())

    def test_hard_kill_during_reverse_staging_recovers_and_cleans_staging(self):
        import subprocess
        import textwrap

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            release = state / "releases" / "r1"
            (release / "skills" / "alpha").mkdir(parents=True)
            (release / "skills" / "alpha" / "SKILL.md").write_bytes(b"release skill\n")
            skill_dir = root / "skills" / "alpha"
            (skill_dir / "sub").mkdir(parents=True)
            skill_md = skill_dir / "SKILL.md"
            helper = skill_dir / "sub" / "helper.txt"
            skill_md.write_bytes(b"copy skill\n")
            helper.write_bytes(b"helper\n")
            previous = {
                str(skill_md): {"before": {"kind": "missing"}, "current": tx.snapshot(skill_md), "routes": ["codex"]},
                str(helper): {"before": {"kind": "missing"}, "current": tx.snapshot(helper), "routes": ["codex"]},
            }
            active = state / "active"
            mutations = [
                SimpleNamespace(path=active, content=None, link=release, mode=None, routes=("codex",)),
                SimpleNamespace(path=skill_dir, content=None, link=active / "skills" / "alpha", mode=None, routes=("codex",)),
            ]
            changes = tx.differences(mutations, previous)
            record = tx.history({"owned": previous}, changes, checkout=str(root), revision="r1", root=release, routes={})
            tx.commit(state, changes, record)

            scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
            undone = reverse_changes(changes)
            child = textwrap.dedent(f"""
                import os, sys
                from pathlib import Path
                sys.path.insert(0, {scripts_dir!r})
                import transactions as tx

                state = Path({str(state)!r})
                skill_dir = Path({str(skill_dir)!r})
                undone = {undone!r}
                real_fsync = tx.os.fsync

                def kill_while_staging(fd):
                    real_fsync(fd)
                    if not tx.is_link(skill_dir) and any(skill_dir.rglob(".harness-*")):
                        os._exit(99)

                tx.os.fsync = kill_while_staging
                tx.commit(state, undone, {{"revision": "r0"}})
            """)
            proc = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 99, msg=proc.stderr or proc.stdout)
            staged_dirs = [p for p in skill_dir.rglob(".harness-*") if p.is_dir()]
            self.assertEqual(len(staged_dirs), 1)
            self.assertTrue((staged_dirs[0] / "entry").exists())
            self.assertTrue((state / "pending.json").exists())

            self.assertTrue(tx.recover(state))
            self.assertTrue(tx.is_link(skill_dir))
            self.assertEqual((skill_dir / "SKILL.md").read_bytes(), b"release skill\n")
            self.assertEqual((release / "skills" / "alpha" / "SKILL.md").read_bytes(), b"release skill\n")
            self.assertEqual(list(skill_dir.rglob(".harness-*")), [])
            self.assertFalse((state / "pending.json").exists())
            self.assertFalse(staged_dirs[0].exists())

            # Recovery rejects both an unrecorded .harness-* directory and a tampered journaled staging directory.
            tx.save_json(state / "pending.json", {"tx_id": "abc123def456", "changes": changes, "result": {"revision": "other"}})
            tx._remove_entry(skill_dir)
            skill_dir.mkdir()
            stranger = skill_dir / ".harness-stranger"
            stranger.mkdir()
            (stranger / "mine.txt").write_bytes(b"mine\n")
            with self.assertRaisesRegex(tx.Conflict, "Expected a file or link"):
                tx.recover(state)
            self.assertTrue((stranger / "mine.txt").exists())
            (stranger / "mine.txt").unlink()
            stranger.rmdir()

            recorded_stage = skill_dir / ".harness-abc123def456"
            recorded_stage.mkdir()
            user_file = recorded_stage / "keep.txt"
            user_file.write_bytes(b"mine\n")
            tx.save_json(state / "pending.json", {
                "tx_id": "abc123def456",
                "staging": {str(skill_dir): str(recorded_stage)},
                "changes": changes,
                "result": {"revision": "other"},
            })
            with self.assertRaisesRegex(tx.Conflict, "Temporary staging directory conflicts"):
                tx.recover(state)
            self.assertEqual(user_file.read_bytes(), b"mine\n")
            (state / "pending.json").unlink()

    def test_reverse_commit_refuses_user_empty_dir_replacing_junction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            release = state / "releases" / "r1"
            (release / "skills" / "alpha").mkdir(parents=True)
            (release / "skills" / "alpha" / "SKILL.md").write_bytes(b"release skill\n")
            skill_dir = root / "skills" / "alpha"
            (skill_dir / "sub").mkdir(parents=True)
            skill_md = skill_dir / "SKILL.md"
            helper = skill_dir / "sub" / "helper.txt"
            skill_md.write_bytes(b"copy skill\n")
            helper.write_bytes(b"helper\n")
            previous = {
                str(skill_md): {"before": {"kind": "missing"}, "current": tx.snapshot(skill_md), "routes": ["codex"]},
                str(helper): {"before": {"kind": "missing"}, "current": tx.snapshot(helper), "routes": ["codex"]},
            }
            active = state / "active"
            mutations = [
                SimpleNamespace(path=active, content=None, link=release, mode=None, routes=("codex",)),
                SimpleNamespace(path=skill_dir, content=None, link=active / "skills" / "alpha", mode=None, routes=("codex",)),
            ]
            changes = tx.differences(mutations, previous)
            record = tx.history({"owned": previous}, changes, checkout=str(root), revision="r1", root=release, routes={})
            tx.commit(state, changes, record)

            tx._remove_entry(skill_dir)
            skill_dir.mkdir()

            with self.assertRaisesRegex(tx.Conflict, "Expected a file or link"):
                tx.commit(state, reverse_changes(changes), {"revision": "r0"})
            self.assertFalse((state / "pending.json").exists())
            self.assertFalse(tx.is_link(skill_dir))
            self.assertTrue(skill_dir.is_dir())
            self.assertEqual(list(skill_dir.iterdir()), [])
            self.assertFalse(tx.recover(state))

    def test_junction_is_recognized_as_owned_link_by_snapshot_and_verify(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "target"
            target.mkdir()
            link = root / "junction"
            link.mkdir()
            with patch.object(Path, "is_junction", return_value=True), \
                 patch.object(tx.os, "readlink", return_value=str(target)):
                self.assertTrue(tx.is_link(link))
                snap = tx.snapshot(link)
                self.assertEqual(snap, {"kind": "link", "target": str(target)})
                self.assertIsNone(verify_install.check_owned(link, {"current": snap}))


class LivePaths(unittest.TestCase):
    def test_licence_files_ship_with_releases(self):
        self.assertIn("LICENSE", harness.LIVE_PATHS)
        self.assertIn("THIRD_PARTY_NOTICES.md", harness.LIVE_PATHS)


if __name__ == "__main__":
    unittest.main()
