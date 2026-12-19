#!/usr/bin/env python3
"""glacier: dependency-free, content-addressed directory snapshots.

Every file version is stored once under objects/ab/cdef... keyed by its
SHA-256, so later snapshots only add what changed. Restoring re-hashes every
written byte against the manifest and fails loudly on any mismatch.

Symlinks are followed: a link to a file is stored as that file's content, and
directory links are not traversed (the default rule of os.walk).
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import time

FORMAT, CHUNK, DEFAULT_REPO = 1, 1 << 20, ".glacier"


def fail(message, code=2):
    """Print an error to stderr and exit non-zero."""
    print(f"glacier: error: {message}", file=sys.stderr)
    raise SystemExit(code)


def warn(message):
    print(f"glacier: warning: {message}", file=sys.stderr)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, data):
    """Write atomically so a crash never leaves a half-written manifest."""
    temp = f"{path}.{os.getpid()}.tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, sort_keys=True)
    os.replace(temp, path)


def read_json(path, what):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        fail(f"{what} not found: {path}")
    except (OSError, ValueError) as exc:
        fail(f"cannot read {what} {path}: {exc}")


class Repo:
    """A snapshot repository: a config file, objects/ and snapshots/."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.objects = os.path.join(self.root, "objects")
        self.snaps = os.path.join(self.root, "snapshots")
        self.config = os.path.join(self.root, "glacier.json")

    def open(self, create=False):
        if not create:
            config = read_json(self.config, "repository")
            if not isinstance(config, dict) or config.get("format") != FORMAT:
                fail(f"unsupported repository: {self.root}")
            return
        if os.path.exists(self.config):
            fail(f"repository already exists: {self.root}")
        os.makedirs(self.objects, exist_ok=True)
        os.makedirs(self.snaps, exist_ok=True)
        write_json(self.config, {"format": FORMAT})

    def blob_path(self, digest):
        return os.path.join(self.objects, digest[:2], digest[2:])

    def put(self, digest, src):
        """Store a copy of src under digest; True when the blob is new."""
        dest = self.blob_path(digest)
        if os.path.exists(dest):
            return False  # already stored: dedupe hit
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        temp = f"{dest}.{os.getpid()}.tmp"
        shutil.copyfile(src, temp)
        if sha256_file(temp) != digest:
            os.unlink(temp)
            fail(f"source changed while snapshotting: {src}")
        os.replace(temp, dest)
        return True

    def manifests(self):
        """Return {snapshot_id: manifest}, oldest first."""
        if not os.path.isdir(self.snaps):
            return {}
        found = {}
        for name in sorted(os.listdir(self.snaps)):
            if name.endswith(".json"):
                data = read_json(os.path.join(self.snaps, name), "snapshot")
                if not isinstance(data, dict) or "entries" not in data:
                    fail(f"corrupt snapshot manifest: {name}")
                found[data.get("id", name[:-5])] = data
        return dict(sorted(found.items()))

    def resolve(self, ref):
        """Accept a full snapshot id or any unambiguous prefix of one."""
        found = self.manifests()
        if ref in found:
            return ref, found[ref]
        matches = sorted(key for key in found if ref and key.startswith(ref))
        if not matches:
            fail(f"unknown snapshot: {ref}")
        if len(matches) > 1:
            fail(f"ambiguous snapshot {ref}: {', '.join(matches)}")
        return matches[0], found[matches[0]]


def take_snapshot(repo, source, message):
    """Walk source, store new blobs, write a manifest; return stats."""
    source = os.path.abspath(source)
    if not os.path.isdir(source):
        fail(f"not a directory: {source}")
    entries, added, skipped = [], 0, 0
    onerror = lambda exc: warn(f"cannot enter {exc.filename}: {exc.strerror}")
    for folder, dirs, files in os.walk(source, onerror=onerror):
        dirs[:] = sorted(d for d in dirs
                         if os.path.abspath(os.path.join(folder, d)) != repo.root)
        for name in sorted(files):
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, source).replace(os.sep, "/")
            try:
                if not os.path.isfile(path):
                    warn(f"skipped non-regular file: {rel}")
                    continue
                digest = sha256_file(path)
                added += repo.put(digest, path)
                st = os.stat(path)
                entries.append({"p": rel, "h": digest, "s": st.st_size,
                                "m": st.st_mode & 0o7777, "mt": int(st.st_mtime)})
            except OSError as exc:
                warn(f"skipped {rel}: {exc}")
                skipped += 1
    entries.sort(key=lambda entry: entry["p"])
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    body = json.dumps([entries, message], sort_keys=True).encode("utf-8")
    snap_id = f"{stamp}-{hashlib.sha256(body).hexdigest()[:6]}"
    manifest = {"id": snap_id, "format": FORMAT, "created": stamp,
                "source": source, "message": message, "entries": entries}
    write_json(os.path.join(repo.snaps, snap_id + ".json"), manifest)
    return manifest, added, skipped


def restore(repo, manifest, dest, link, force):
    """Rebuild manifest into dest, verifying every checksum; return count."""
    dest = os.path.abspath(dest)
    if os.path.isfile(dest):
        fail(f"destination is a file: {dest}")
    if os.path.isdir(dest) and os.listdir(dest) and not force:
        fail(f"destination is not empty: {dest} (use --force to overwrite files)")
    os.makedirs(dest, exist_ok=True)
    for entry in manifest["entries"]:
        target = os.path.join(dest, *entry["p"].split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.lexists(target):
            os.unlink(target)
        blob = repo.blob_path(entry["h"])
        if not os.path.isfile(blob) or sha256_file(blob) != entry["h"]:
            fail(f"missing or corrupt object {entry['h']} for {entry['p']}")
        if link:
            try:
                os.link(blob, target)
                continue  # linked files share the store's inode: no copy, no chmod
            except OSError:
                pass  # cross-device or unsupported: fall back to a verified copy
        shutil.copyfile(blob, target)
        if sha256_file(target) != entry["h"]:
            os.unlink(target)
            fail(f"checksum mismatch after restore: {entry['p']}")
        try:
            os.chmod(target, entry.get("m", 0o644))
            if entry.get("mt"):
                os.utime(target, (entry["mt"], entry["mt"]))
        except OSError:
            pass
    return len(manifest["entries"])


def diff_entries(old, new):
    """Human-readable change list between two manifests."""
    left = {entry["p"]: entry for entry in old["entries"]}
    right = {entry["p"]: entry for entry in new["entries"]}
    lines = []
    for path in sorted(set(left) | set(right)):
        a, b = left.get(path), right.get(path)
        if a is None or b is None:
            lines.append(f"{'+' if a is None else '-'} {path}")
        elif a.get("h") != b.get("h"):
            lines.append(f"~ {path}")
        elif a.get("m") != b.get("m"):
            lines.append(f"m {path}")
    return lines


def verify(repo):
    """Re-hash every stored object a snapshot references; 1 if anything is bad."""
    manifests = repo.manifests()
    if not manifests:
        print("no snapshots")
        return 0
    checked, bad = set(), 0
    for manifest in manifests.values():
        for entry in manifest["entries"]:
            digest = entry["h"]
            if digest in checked:
                continue
            checked.add(digest)
            blob = repo.blob_path(digest)
            if not os.path.isfile(blob) or sha256_file(blob) != digest:
                kind = "MISSING" if not os.path.isfile(blob) else "CORRUPT"
                print(f"{kind} {digest} ({entry['p']})")
                bad += 1
    print(f"{len(checked) - bad} objects verified, {bad} bad, {len(manifests)} snapshots")
    return 1 if bad else 0


def prune(repo, keep):
    """Delete the oldest snapshots, keeping the newest keep."""
    doomed = list(repo.manifests())[:-keep]
    for snap_id in doomed:
        os.unlink(os.path.join(repo.snaps, snap_id + ".json"))
        print(f"pruned {snap_id}")
    if not doomed:
        print("nothing to prune")
    return len(doomed)


def gc(repo):
    """Delete objects that no remaining snapshot references."""
    referenced = {repo.blob_path(e["h"]) for m in repo.manifests().values() for e in m["entries"]}
    removed = freed = 0
    for folder, _, names in os.walk(repo.objects):
        for name in names:
            path = os.path.join(folder, name)
            if path in referenced:
                continue
            try:
                os.chmod(path, 0o600)
                freed += os.path.getsize(path)
                os.unlink(path)
                removed += 1
            except OSError as exc:
                warn(f"cannot remove {path}: {exc}")
    for folder, _, _ in os.walk(repo.objects, topdown=False):
        if folder != repo.objects and not os.listdir(folder):
            os.rmdir(folder)
    print(f"removed {removed} unreferenced objects, freed {freed} bytes")


def show_list(repo):
    manifests = repo.manifests()
    if not manifests:
        print("no snapshots yet")
    for snap_id, manifest in manifests.items():
        size = sum(entry.get("s", 0) for entry in manifest["entries"])
        print(f"{snap_id} {len(manifest['entries']):>4} files {size:>10} B  {manifest.get('message', '')}")


def show_stats(repo):
    manifests = repo.manifests()
    logical = sum(entry.get("s", 0) for manifest in manifests.values()
                  for entry in manifest["entries"])
    stored = files = 0
    for folder, _, names in os.walk(repo.objects):
        for name in names:
            files += 1
            stored += os.path.getsize(os.path.join(folder, name))
    ratio = f"{logical / stored:.2f}x" if stored else "n/a"
    print(f"snapshots {len(manifests)}, logical {logical} bytes")
    print(f"stored    {stored} bytes in {files} objects")
    print(f"dedupe    {max(0, logical - stored)} bytes saved ({ratio})")


def build_parser():
    parser = argparse.ArgumentParser(prog="glacier", description="Dependency-free, content-addressed snapshots.")
    parser.add_argument("-r", "--repo", default=DEFAULT_REPO, help="repository directory (default: .glacier)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create an empty snapshot repository")
    snap = sub.add_parser("snap", help="snapshot a directory")
    snap.add_argument("source")
    snap.add_argument("-m", "--message", default="")
    sub.add_parser("list", help="list snapshots, oldest first")
    diff = sub.add_parser("diff", help="show what changed between two snapshots")
    diff.add_argument("a")
    diff.add_argument("b")
    sub.add_parser("verify", help="re-hash every stored object")
    rest = sub.add_parser("restore", help="restore a snapshot into a directory")
    rest.add_argument("snapshot")
    rest.add_argument("dest")
    rest.add_argument("--link", action="store_true",
                      help="hardlink blobs instead of copying (shares inodes with the store)")
    rest.add_argument("--force", action="store_true", help="allow a non-empty destination")
    pruner = sub.add_parser("prune", help="delete the oldest snapshots")
    pruner.add_argument("-k", "--keep", type=int, default=5)
    sub.add_parser("gc", help="delete objects no snapshot references")
    sub.add_parser("stats", help="report logical vs stored bytes")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    repo = Repo(args.repo)
    try:
        repo.open(create=args.command == "init")
        if args.command == "init":
            print(f"initialised repository at {repo.root}")
        elif args.command == "snap":
            manifest, added, skipped = take_snapshot(repo, args.source, args.message)
            print(f"snapshot {manifest['id']}: {len(manifest['entries'])} files, {added} new, {skipped} skipped")
        elif args.command == "list":
            show_list(repo)
        elif args.command == "diff":
            _, old = repo.resolve(args.a)
            _, new = repo.resolve(args.b)
            print("\n".join(diff_entries(old, new)) or "no changes")
        elif args.command == "verify":
            return verify(repo)
        elif args.command == "restore":
            snap_id, manifest = repo.resolve(args.snapshot)
            count = restore(repo, manifest, args.dest, args.link, args.force)
            print(f"restored {count} entries from {snap_id} into {os.path.abspath(args.dest)}")
        elif args.command == "prune":
            if args.keep < 1:
                fail("--keep must be at least 1")
            prune(repo, args.keep)
        elif args.command == "gc":
            gc(repo)
        elif args.command == "stats":
            show_stats(repo)
    except OSError as exc:
        fail(str(exc))
    except KeyboardInterrupt:
        fail("interrupted", 130)
    return 0


if __name__ == "__main__":
    sys.exit(main())
