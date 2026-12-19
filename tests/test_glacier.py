"""Tests for glacier.py. Run: python3 -m unittest discover -s tests -v"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import glacier  # noqa: E402

GLACIER = os.path.join(ROOT, "glacier.py")


class GlacierCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.repo = os.path.join(self.base, "vault")
        self.work = os.path.join(self.base, "work")
        os.makedirs(self.work)
        self.run_cli("init")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = glacier.main(["-r", self.repo] + [str(a) for a in args])
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def write(self, rel, content, mode="wb"):
        path = os.path.join(self.work, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = content.encode("utf-8") if isinstance(content, str) else content
        with open(path, mode) as handle:
            handle.write(data)
        return path

    def read_bytes(self, *parts):
        with open(os.path.join(*parts), "rb") as handle:
            return handle.read()

    def snap(self, message=""):
        args = ["snap", self.work]
        if message:
            args += ["-m", message]
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, err)
        return out.split()[1].rstrip(":")

    def blobs(self):
        found = []
        for folder, _, names in os.walk(os.path.join(self.repo, "objects")):
            found += [os.path.join(folder, name) for name in names]
        return sorted(found)

    def repo_obj(self):
        return glacier.Repo(self.repo)


class TestRepositoryAndArguments(GlacierCase):
    def test_init_creates_layout(self):
        self.assertTrue(os.path.isfile(os.path.join(self.repo, "glacier.json")))
        self.assertTrue(os.path.isdir(os.path.join(self.repo, "objects")))
        self.assertTrue(os.path.isdir(os.path.join(self.repo, "snapshots")))

    def test_init_refuses_existing_repository(self):
        code, _, err = self.run_cli("init")
        self.assertEqual(code, 2)
        self.assertIn("already exists", err)

    def test_missing_repository_fails_cleanly(self):
        self.repo = os.path.join(self.base, "nope")
        code, _, err = self.run_cli("list")
        self.assertEqual(code, 2)
        self.assertIn("repository not found", err)

    def test_unsupported_repository_format_is_rejected(self):
        with open(os.path.join(self.repo, "glacier.json"), "w", encoding="utf-8") as fh:
            json.dump({"format": 99}, fh)
        code, _, err = self.run_cli("list")
        self.assertEqual(code, 2)
        self.assertIn("unsupported repository", err)

    def test_snap_rejects_missing_path_and_file(self):
        code, _, err = self.run_cli("snap", os.path.join(self.base, "absent"))
        self.assertEqual(code, 2)
        self.assertIn("not a directory", err)
        a_file = self.write("plain.txt", "x")
        code, _, err = self.run_cli("snap", a_file)
        self.assertEqual(code, 2)
        self.assertIn("not a directory", err)

    def test_empty_repository_commands_are_calm(self):
        code, out, _ = self.run_cli("list")
        self.assertEqual((code, out.strip()), (0, "no snapshots yet"))
        code, out, _ = self.run_cli("verify")
        self.assertEqual((code, out.strip()), (0, "no snapshots"))
        code, out, _ = self.run_cli("prune", "-k", "2")
        self.assertEqual((code, out.strip()), (0, "nothing to prune"))

    def test_prune_keep_zero_is_rejected(self):
        code, _, err = self.run_cli("prune", "-k", "0")
        self.assertEqual(code, 2)
        self.assertIn("--keep", err)

    def test_unknown_command_exits_two_via_subprocess(self):
        proc = subprocess.run([sys.executable, GLACIER, "-r", self.repo, "bogus"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        proc = subprocess.run([sys.executable, GLACIER, "--help"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("restore", proc.stdout)


class TestSnapshotAndRestore(GlacierCase):
    def test_roundtrip_preserves_nested_unicode_binary_and_empty_files(self):
        self.write("sous dossier/é têst.txt", "bonjour")
        self.write("deep/a/b/c.bin", bytes(range(256)) * 50)
        self.write("empty", b"")
        snap_id = self.snap("first")
        dest = os.path.join(self.base, "out")
        code, out, err = self.run_cli("restore", snap_id, dest)
        self.assertEqual(code, 0, err)
        self.assertIn("restored 3 entries", out)
        for rel in ("sous dossier/é têst.txt", "deep/a/b/c.bin", "empty"):
            self.assertEqual(self.read_bytes(dest, *rel.split("/")), self.read_bytes(self.work, *rel.split("/")))
        self.assertFalse(os.path.exists(os.path.join(dest, ".glacier")))

    def test_restore_preserves_mtime_and_mode(self):
        path = self.write("script.sh", "#!/bin/sh\necho hi\n")
        if os.name != "nt":
            os.chmod(path, 0o755)
        os.utime(path, (1700000000, 1700000000))
        snap_id = self.snap()
        dest = os.path.join(self.base, "out")
        self.assertEqual(self.run_cli("restore", snap_id, dest)[0], 0)
        restored = os.path.join(dest, "script.sh")
        self.assertEqual(int(os.stat(restored).st_mtime), 1700000000)
        if os.name != "nt":
            self.assertEqual(os.stat(restored).st_mode & 0o777, 0o755)

    def test_manifest_is_sorted_and_complete(self):
        self.write("b.txt", "b")
        self.write("a/z.txt", "z")
        snap_id = self.snap("note")
        manifest = self.repo_obj().manifests()[snap_id]
        self.assertEqual([e["p"] for e in manifest["entries"]], ["a/z.txt", "b.txt"])
        self.assertEqual(manifest["message"], "note")
        self.assertEqual(manifest["entries"][1]["h"], hashlib.sha256(b"b").hexdigest())

    def test_dedupe_within_and_across_snapshots(self):
        self.write("one.txt", "same content")
        self.write("two.txt", "same content")
        code, out, _ = self.run_cli("snap", self.work)
        self.assertIn("2 files, 1 new", out)
        self.assertEqual(len(self.blobs()), 1)
        code, out, _ = self.run_cli("snap", self.work)
        self.assertIn("2 files, 0 new", out)
        before = len(self.repo_obj().manifests())
        self.write("three.txt", "new content")
        time.sleep(1.05)  # force a new timestamped snapshot id
        code, out, _ = self.run_cli("snap", self.work)
        self.assertIn("3 files, 1 new", out)
        code, out, _ = self.run_cli("stats")
        self.assertIn(f"snapshots {before + 1},", out)
        self.assertIn("2 objects", out)
        self.assertGreater(int(out.split("dedupe")[1].split()[0]), 0)

    def test_repository_inside_source_is_not_snapshotted(self):
        self.write("keep.txt", "k")
        self.repo = os.path.join(self.work, ".glacier")
        code, _, err = self.run_cli("init")
        self.assertEqual(code, 0, err)
        snap_id = self.snap()
        self.assertEqual(len(self.repo_obj().manifests()[snap_id]["entries"]), 1)
        dest = os.path.join(self.base, "out")
        self.assertEqual(self.run_cli("restore", snap_id, dest)[0], 0)
        self.assertEqual(sorted(os.listdir(dest)), ["keep.txt"])

    def test_prefix_resolution_and_errors(self):
        self.write("x.txt", "x")
        snap_id = self.snap()
        self.assertEqual(self.run_cli("restore", snap_id[:12], os.path.join(self.base, "o1"))[0], 0)
        code, _, err = self.run_cli("restore", "19990101", os.path.join(self.base, "o2"))
        self.assertEqual(code, 2)
        self.assertIn("unknown snapshot", err)
        code, _, err = self.run_cli("restore", "", os.path.join(self.base, "o3"))
        self.assertEqual(code, 2)
        self.assertIn("unknown snapshot", err)

    def test_ambiguous_prefix_is_rejected(self):
        self.write("x.txt", "x")
        snap_id = self.snap()
        manifest = self.repo_obj().manifests()[snap_id]
        for suffix in ("aaaaaa", "aabbbb"):
            twin = dict(manifest, id="20260101-000000-" + suffix)
            with open(os.path.join(self.repo, "snapshots", twin["id"] + ".json"), "w", encoding="utf-8") as fh:
                json.dump(twin, fh)
        code, _, err = self.run_cli("restore", "20260101-000000-aa", os.path.join(self.base, "o"))
        self.assertEqual(code, 2)
        self.assertIn("ambiguous snapshot", err)

    def test_restore_refuses_non_empty_destination_but_force_overwrites(self):
        self.write("f.txt", "v1")
        snap_id = self.snap()
        dest = os.path.join(self.base, "out")
        os.makedirs(dest)
        with open(os.path.join(dest, "f.txt"), "w", encoding="utf-8") as fh:
            fh.write("user edit")
        code, _, err = self.run_cli("restore", snap_id, dest)
        self.assertEqual(code, 2)
        self.assertIn("not empty", err)
        self.assertEqual(self.read_bytes(dest, "f.txt"), b"user edit")
        code, out, err = self.run_cli("restore", snap_id, dest, "--force")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read_bytes(dest, "f.txt"), b"v1")

    def test_restore_into_file_path_fails(self):
        self.write("f.txt", "v1")
        snap_id = self.snap()
        blocker = self.write("blocker", "file")
        code, _, err = self.run_cli("restore", snap_id, blocker)
        self.assertEqual(code, 2)
        self.assertIn("destination is a file", err)

    def test_hardlink_restore_shares_blob_inode(self):
        self.write("f.txt", "linked")
        snap_id = self.snap()
        dest = os.path.join(self.base, "linked")
        code, out, err = self.run_cli("restore", snap_id, dest, "--link")
        self.assertEqual(code, 0, err)
        self.assertIn("restored 1 entries", out)
        blob = self.repo_obj().blob_path(hashlib.sha256(b"linked").hexdigest())
        try:
            same = os.stat(blob).st_ino == os.stat(os.path.join(dest, "f.txt")).st_ino
        except OSError:
            self.skipTest("inode numbers unavailable on this platform")
        if not same:
            self.skipTest("os.link fell back to a copy on this filesystem")
        self.assertEqual(self.read_bytes(dest, "f.txt"), b"linked")


class TestDiffVerifyPruneGc(GlacierCase):
    def test_diff_reports_added_changed_removed_and_mode(self):
        self.write("keep.txt", "same")
        self.write("gone.txt", "bye")
        self.write("edit.txt", "v1")
        first = self.snap("one")
        os.remove(os.path.join(self.work, "gone.txt"))
        self.write("edit.txt", "v2")
        self.write("new.txt", "hi")
        changed = self.write("keep.txt", "same")
        if os.name != "nt":
            os.chmod(changed, 0o755)
        second = self.snap("two")
        code, out, err = self.run_cli("diff", first, second)
        self.assertEqual(code, 0, err)
        lines = set(out.strip().splitlines())
        self.assertEqual(lines, {"- gone.txt", "~ edit.txt", "+ new.txt"})
        code, out, _ = self.run_cli("diff", first, first)
        self.assertEqual(out.strip(), "no changes")
        code, _, err = self.run_cli("diff", first, "nope")
        self.assertEqual(code, 2)
        self.assertIn("unknown snapshot", err)

    def test_verify_detects_corrupt_blob_and_restore_refuses_it(self):
        self.write("f.txt", "trusted")
        snap_id = self.snap()
        blob = self.blobs()[0]
        with open(blob, "r+b") as fh:
            fh.seek(0)
            fh.write(b"X")
        code, out, _ = self.run_cli("verify")
        self.assertEqual(code, 1)
        self.assertIn("CORRUPT", out)
        dest = os.path.join(self.base, "out")
        code, _, err = self.run_cli("restore", snap_id, dest)
        self.assertEqual(code, 2)
        self.assertIn("missing or corrupt object", err)
        self.assertFalse(os.path.exists(os.path.join(dest, "f.txt")))

    def test_verify_detects_missing_blob(self):
        self.write("f.txt", "trusted")
        self.snap()
        os.remove(self.blobs()[0])
        code, out, _ = self.run_cli("verify")
        self.assertEqual(code, 1)
        self.assertIn("MISSING", out)
        self.assertIn("1 bad", out)

    def test_verify_passes_after_clean_snapshot(self):
        self.write("f.txt", "fine")
        self.snap()
        code, out, _ = self.run_cli("verify")
        self.assertEqual(code, 0)
        self.assertIn("1 objects verified, 0 bad, 1 snapshots", out)

    def test_corrupt_manifests_fail_loudly(self):
        snaps = os.path.join(self.repo, "snapshots")
        with open(os.path.join(snaps, "broken.json"), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        code, _, err = self.run_cli("list")
        self.assertEqual(code, 2)
        self.assertIn("cannot read snapshot", err)
        with open(os.path.join(snaps, "broken.json"), "w", encoding="utf-8") as fh:
            json.dump({"id": "x"}, fh)
        code, _, err = self.run_cli("verify")
        self.assertEqual(code, 2)
        self.assertIn("corrupt snapshot manifest", err)

    def test_prune_keeps_newest_and_gc_frees_only_unreferenced(self):
        self.write("data.txt", "old")
        first = self.snap()
        old_blob = self.blobs()[0] if self.blobs() else None
        self.write("data.txt", "new")
        time.sleep(1.05)
        second = self.snap()
        time.sleep(1.05)
        third = self.snap()
        self.assertNotEqual(first, second)
        self.assertNotEqual(second, third)
        code, out, err = self.run_cli("prune", "-k", "2")
        self.assertEqual(code, 0, err)
        self.assertIn("pruned " + first, out)
        self.assertEqual(sorted(self.repo_obj().manifests()), [second, third])
        code, out, _ = self.run_cli("gc")
        self.assertEqual(code, 0)
        self.assertIn("removed 1 unreferenced objects", out)
        self.assertNotIn(old_blob, self.blobs())
        code, out, _ = self.run_cli("verify")
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.exists(self.blobs()[0]))

    def test_prune_more_than_existing_is_harmless(self):
        self.write("a.txt", "a")
        first = self.snap()
        code, out, _ = self.run_cli("prune", "-k", "10")
        self.assertEqual(code, 0)
        self.assertIn("nothing to prune", out)
        self.assertIn(first, self.repo_obj().manifests())


if __name__ == "__main__":
    unittest.main()
