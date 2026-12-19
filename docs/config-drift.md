# Check for configuration drift

`tools/config_drift.py` compares a named baseline with an explicit list of
local Linux configuration files. It needs Python 3.10+ with SQLite. Run it
as the owner of the files in a trusted directory. No services, hooks or
privileged commands are installed.

## Try it on a copy

From the checkout, use a temporary copy of the configuration shipped by
the CX core package.

```bash
work=$(mktemp -d)
cp packages/cx-core/debian/cx.yaml "$work/cx.yaml"
drift() { python3 tools/config_drift.py --store "$work/state" "$@"; }

drift capture test "$work/cx.yaml"
drift check test
sed -i 's/level: INFO/level: DEBUG/' "$work/cx.yaml"
drift check test --diff    # exits 1
drift check test --restore
drift history test
drift history test --summary
```

The diff shows the old and new log level. Restore writes the captured
bytes back to the copy. A second check should be silent and exit 0.

## Monitor changes

Use `drift watch test --interval 1` in the same shell. Edit the copy in
another terminal. The foreground watcher writes one alert per transition
to stdout, including recovery and further edits to a file already in drift.
A file that stays different prints once at startup and then stays quiet.
Press Ctrl+C to stop. The default polling interval is two seconds after
each scan. Changes reverted between scans can be missed.

Use `--diff` to include unified content diffs and permission or owner changes.
This can reveal sensitive data in a terminal or log. Without the flag,
alerts contain just a status and path. A check exits 0 when everything
matches or was successfully restored, 1 when differences remain, and 2
on input or I/O failure. A failed scan stops the watcher so an unreadable
file cannot be mistaken for a clean scan.

## Baselines and history

- Pass one or more existing UTF-8 text files of at most 1 MiB each to
  `capture`. Relative paths become absolute. New files outside the list
  are ignored. A name is never overwritten. Capture the next approved
  version under a new name.
- Each baseline has its own SQLite file under
  `~/.local/state/cx/drift` or the directory passed to `--store`.
  The directory must be private (0700) and owned by the caller. Snapshots
  contain **plaintext copies**. Keep them outside the checkout and out
  of shared directories. Use only baselines you captured and trust.
- `history` lists UTC timestamps, paths and transitions. `--summary`
  groups counts by UTC day, path and state. Repeated observations of
  identical drift do not inflate the totals. A timestamp is when the
  tool observed the transition. File ownership does not identify who
  changed a file. No editor identity is inferred.
- Removing a baseline database while the tool is stopped removes its
  snapshot and history together. Keep a backup if you need either.

## Optional restoration

Checks and watches only write their own state by default. Use
`check NAME --restore` for one pass, or `watch NAME --restore` to revert
each observed edit until interrupted. This discards changes. Review a diff
first, back up work you need, and stop the watcher before planned edits.

Restore stages a temporary file in the destination directory, checks
the observed file again, restores bytes, group and mode, and verifies
the result. A missing file can be recreated if its parent still exists.
Files are handled individually. An error can leave earlier repairs in
place. No parent directory is created and no service is reloaded.

Use one watcher per baseline, without other concurrent writers during
repairs. The final recheck and rename are separate operations. This is
for ordinary configuration management in trusted directories, with no
protection against hostile filesystem changes. Symlinks, hard links and
special files are rejected. Extended attributes are unsupported at
capture and block replacement. Restore also refuses a staged file with
inherited attributes (including an access ACL inherited from a directory)
before writing any saved contents. Ownership changes and special
permission bits require manual review before repair. Use a local filesystem that
supports Unix permissions, hard links and SQLite locking.

Run the tests with `python3 tests/test_config_drift.py`.
