# APT version pins

Use `tools/package_pins.py` to manage one Debian APT preferences fragment.
The tool uses Python 3.9+ on Unix and needs no external packages. It never
invokes a package manager. The file defaults to `cx-pins.pref` in the
current directory. A staged file outside APT's search path has no effect
on upgrades.

## Stage and share a policy

Run from the repository root. Replace these illustrative versions with
versions available on the target machine.

```sh
stage=$(mktemp -d)
pin() { python3 tools/package_pins.py --file "$stage/cx-pins.pref" "$@"; }
pin add 'postgresql@14.10' --dry-run
pin add 'postgresql@14.10'
pin add 'python3@3.11.*'
pin list
pin check
pin export > "$stage/pins.json"
python3 tools/package_pins.py --file "$stage/copy.pref" import "$stage/pins.json"
cmp "$stage/cx-pins.pref" "$stage/copy.pref"
```

Exact versions include the Debian epoch and revision when present.
A trailing `.*` allows updates inside a version family. Quote the pattern
to avoid shell expansion. This tool supports ordinary binary package
names, not architecture qualifiers, source names or regular expressions.

The JSON export maps packages to version strings. Import merges entries
and keeps unrelated pins. Duplicate keys, invalid entries and conflicting
versions reject the whole batch. Use `--force` on add or import to explicitly
replace conflicting versions. It cannot bypass validation or take over an
unmanaged file. Use `remove` to release a pin.

```sh
pin add 'postgresql@15.1' --force --dry-run
pin add 'postgresql@15.1' --force
pin remove postgresql
```

## Verify before deploying

Review the generated file. For each package the first specific record
prefers the requested versions at priority 999, below the forced-downgrade
threshold. The next record rejects all other versions at priority -1.
This prevents falling through to an unrequested upgrade if the selected
version disappears. It can also leave a package without an installable
candidate. No packages are installed or downgraded by editing this file.

On a Debian test host, compare the candidate with and without the staged
policy. The following commands ignore other preference fragments for the
second check and do not modify the system.

```sh
mkdir -p "$stage/empty"
apt-cache policy python3
apt-cache -o Dir::Etc::preferences="$stage/cx-pins.pref" \
  -o Dir::Etc::preferencesparts="$stage/empty" policy python3
```

For persistent enforcement, deploy the reviewed fragment as
`/etc/apt/preferences.d/cx-pins.pref` through your normal configuration
management. Use a dedicated, trusted directory and filename. Run
`apt-cache policy python3` and `apt-get -s upgrade` on the target to
verify the combined policy. Earlier matching records can take precedence.
See [apt_preferences(5)](https://manpages.debian.org/trixie/apt/apt_preferences.5.en.html).

**Review pins regularly.** They may block security updates or make
dependencies unsatisfiable. The check command validates the managed
format, not repository availability or dependency resolution. To undo
the policy withdraw only this fragment and verify the candidates again.
Keep hand-written preferences in other files.

## Offline regression tests

```sh
python3 -m unittest discover -s tests -p test_package_pins.py
```
