# glacier — content-addressed directory snapshots in one stdlib file

**Discipline: Sprint** (Code Olympics Winter Championship 2026) · 300 lines, standard library only.

`glacier.py` takes point-in-time snapshots of any directory into a small local
repository, restores any snapshot with every byte re-checked against SHA-256,
shows what changed between snapshots, and reclaims space safely. One file, no
dependencies, Python 3 standard library only.

![Terminal demo of glacier](docs/demo.gif)

*The GIF is rendered from a real run; the raw captured output is in
[`docs/demo_transcript.txt`](docs/demo_transcript.txt) (absolute paths shortened
for display only).*

## The problem it solves

You want history for a folder of plain files — on a server, a laptop or an air-gapped
box — without installing a backup stack. `cp -r` gives no history, `git` bloats on
binaries, and full backup tools bring dependencies. `glacier` keeps a tiny
content-addressed store: each distinct file content is stored **once**, keyed by
its SHA-256, and every snapshot is just a small JSON manifest. Repeated snapshots
therefore only add bytes that are actually new, and restoring proves the result.

## Quick start

Requires Python 3 (developed and tested on Python 3.14.7, Windows 11). Nothing to install.

```sh
python3 glacier.py -r vault init                              # create a repository
python3 glacier.py -r vault snap ~/project -m "initial import" # snapshot a directory
python3 glacier.py -r vault list                              # oldest first
python3 glacier.py -r vault diff 20261219-123217-70 20261219-123218-88
python3 glacier.py -r vault restore 20261219-123217-70 restore-here
python3 glacier.py -r vault verify                            # re-hash every stored object
python3 glacier.py -r vault prune -k 5                        # keep the 5 newest snapshots
python3 glacier.py -r vault gc                                # drop unreferenced objects
python3 glacier.py -r vault stats                             # logical vs stored bytes
```

`-r/--repo` defaults to `.glacier` in the current directory. Snapshot ids may be
given in full or as any unambiguous prefix (the `diff`/`restore` lines above use
18-character prefixes). Exit codes: `0` success, `1` verify found a bad object,
`2` error (message on stderr).

### Commands

| Command | What it does |
|---|---|
| `init` | Creates `vault/glacier.json`, `vault/objects/`, `vault/snapshots/`. Refuses to overwrite an existing repository. |
| `snap DIR [-m MSG]` | Hashes every regular file under `DIR`, stores new blobs, writes a manifest. Files that cannot be read are reported and counted, not fatal. |
| `list` | One line per snapshot: id, file count, logical bytes, message. |
| `diff A B` | `+` added, `-` removed, `~` content changed, `m` mode changed. |
| `restore SNAP DEST [--link] [--force]` | Rebuilds the snapshot into `DEST`. Refuses a non-empty `DEST` unless `--force`. Verifies every object and every written file. |
| `verify` | Re-hashes every object any snapshot references; prints `MISSING`/`CORRUPT` lines and exits 1 if anything is wrong. |
| `prune [-k N]` | Deletes the oldest snapshots, keeping the newest `N` (default 5). |
| `gc` | Deletes objects that no remaining snapshot references. |
| `stats` | Snapshots, logical bytes, stored bytes/objects, dedupe savings. |

## Tests

One command, from the repository root:

```sh
python3 -m unittest discover -s tests -v
```

25 tests, all passing (about 4 s on Windows). The suite drives the CLI through
`glacier.main()` and also spawns a real subprocess for usage errors. Edge cases
named and covered:

- **Input validation** — missing repository, wrong repository format, `init` twice,
  `snap` on a missing path or a plain file, unknown command, `prune -k 0`,
  unknown / empty / ambiguous snapshot prefix.
- **Round trip** — nested directories, accented and spaced file names, empty files,
  binary content (all 256 byte values), mtime restored (and mode on POSIX),
  repository nested inside the snapshotted directory is skipped.
- **Dedupe** — identical files within one snapshot store one blob; an unchanged
  re-snapshot adds zero objects; `stats` reports logical vs stored bytes.
- **Restore safety** — refuses a non-empty destination and leaves it untouched;
  `--force` overwrites; refuses a destination that is a file; refuses a corrupt or
  missing object and leaves no partial file behind; `--link` hardlink path
  (skipped only if the filesystem cannot hardlink).
- **Diff** — added, removed, content-changed; unchanged snapshots print `no changes`;
  mode-only change on POSIX.
- **Integrity** — a single flipped byte in a blob makes `verify` exit 1 with
  `CORRUPT` and makes `restore` refuse; a deleted blob is reported `MISSING`;
  a malformed or incomplete manifest JSON fails loudly with exit 2.
- **Retention** — `prune -k 2` keeps the two newest, `gc` frees exactly the object
  that became unreferenced, `verify` still passes afterwards; pruning more than
  exists is harmless.

What is *not* covered by tests: concurrent writers, Windows ACLs, files changing
mid-snapshot (handled in code, not exercised in tests), and non-Windows platforms.

## Line budget (Sprint)

The event's counter, [`sprint_count.py`](sprint_count.py), is included verbatim at
the repository root (sha256 `906fcb4fb7832642e1e8990a27f655ac497049deb29a2746f4388fc08fc3b515`).

```text
$ python3 sprint_count.py .
   288  glacier.py
   288  TOTAL of 300: inside the limit
       1 test file(s) not counted
```

- Counted: `glacier.py` alone — 288 of 300 lines, no line over 120 characters.
- Free by the rules: `README.md`, `docs/` (demo GIF + transcript text),
  `tests/test_glacier.py`, `.gitignore`.
- `sprint_count.py` is the organisers' own file and is skipped by the counter by name.
- No minified or multi-statement lines: every counted line is ordinary readable
  Python. The only non-stdlib code in the repo is the organisers' counter.

## Main decisions

- **Content-addressed store.** Blobs live at `objects/<first2>/<rest of sha256>`,
  manifests at `snapshots/<id>.json`. Written atomically (temp file + `os.replace`),
  and `put()` re-hashes the temp copy before accepting it, so a file edited while
  being read is rejected rather than stored under the wrong digest.
- **Snapshot ids** are UTC `YYYYMMDD-HHMMSS` plus 6 hex characters of the hash of
  entries and message: sortable, readable, and idempotent for identical content
  taken in the same second with the same message.
- **Restore verifies twice** — the blob is re-hashed before use and the written
  file is re-hashed afterwards; on mismatch the partial file is deleted and the
  command exits 2. Copies are the default because they are safe; `--link` is
  opt-in for speed and documented to share inodes with the store.
- **Fails loudly, never silently.** Corrupt manifests, missing objects, bad
  checksums, invalid arguments: one-line error on stderr, exit 2. Unreadable
  files or folders during `snap` are reported as warnings and counted in the
  summary, so one locked file does not abort an otherwise useful snapshot.
- **Small surface, predictable behaviour.** `restore` never deletes files that
  are not in the manifest; `prune` only removes whole snapshots; `gc` only removes
  unreferenced objects. `verify` deduplicates objects before hashing.
- **Standard library only**, no clever syntax tricks — plain functions and one
  small `Repo` class, so the whole tool can be read in one sitting.

## Known limits

- Symlinks are followed: a link to a file is stored as the target's content and
  restored as a regular file; directory symlinks are not traversed.
- Empty directories and Windows ACLs/ownership are not recorded; mode bits and
  mtime are.
- Special files (FIFOs, sockets, devices) are skipped with a warning.
- No compression or encryption. The store is plain files; protect the folder
  with your operating system's permissions or disk encryption.
- No cross-process lock: one writer per repository at a time. Readers see
  complete files only because writes are atomic.
- The whole manifest is held in memory per operation; fine for hundreds of
  thousands of files, not tuned for millions.
- A snapshot is not atomic across files: a directory being rewritten during
  `snap` may mix moments, though each stored blob is verified against its hash.
- Tested on Windows 11 with Python 3.14.7 only; code uses portable stdlib APIs,
  and POSIX-only assertions in the tests are guarded with `os.name` checks, but
  a Linux/macOS run was not executed here.

## How AI tools were used

- **Lane and idea:** chosen by me (kallok-code); the tool solves a problem I hit
  on machines where installing a backup stack is not an option.
- **Code, tests, README:** drafted with **Hermes Agent** (an AI coding agent,
  model `deepseek-flash`), which I drove from the terminal on 19 December 2026,
  inside the build window that opened 18 December 2026 18:00 UTC. Nothing was
  written before kickoff; `git log` shows the commits from that session.
- **My part:** chose the design constraints (stdlib, content-addressed store,
  verify-on-restore, hardlink opt-in), read and trimmed the code to fit the
  300-line budget with the official counter, ran the test suite and the demo,
  and I can explain every function.
- No AI tool is required to run or test the project; no code generation happens
  at runtime.

## Repository layout

```text
glacier.py                the tool (288 counted lines)
sprint_count.py           official line counter, unmodified
tests/test_glacier.py     25 unittest cases (not counted)
docs/demo.gif             short terminal demo (not counted)
docs/demo_transcript.txt  raw captured output of the demo run (not counted)
README.md                 this file
```

All rights reserved; the event rules require no licence.
