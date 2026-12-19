# Debian package changelogs

Read the changelog for a package in the CX checkout with Python 3.10+.

```sh
python3 apt/scripts/package-changelog.py cx-core
python3 apt/scripts/package-changelog.py cx-core --search "hardware"
```

The default source is `packages/<package>/debian/changelog`. Use `--file`
for a local Debian changelog or gzip archive. Use `--apt` to ask
`apt-get changelog` for the current candidate's changelog on a configured
Debian machine. Only that option can fetch data over the network.
The source package name printed by APT may differ from the binary package
requested. File input preserves the source names recorded in the file.

```sh
python3 apt/scripts/package-changelog.py curl --apt --security
python3 apt/scripts/package-changelog.py curl \
  --file /usr/share/doc/curl/changelog.Debian.gz \
  --compare '8.14.1-2+deb13u5' '8.14.1-2+deb13u7' --json > changes.json
```

The comparison excludes the old version and includes the new one, using
the dependency optimizer's Debian version ordering for epochs, prereleases
and numeric revisions. Bounds need not be releases present in the file.
Only entries in the supplied history can be returned.

Search uses a case-insensitive literal substring across source names,
versions, distributions and change notes. The security marker recognizes
security suites, CVE and DSA references and common security-fix wording.
Treat it as a reading aid. Entries can omit these terms or mention a fix
in another release. Filters combine, and JSON export preserves file order
and continuation lines. An empty match exports an empty array. Fetch
failures, absent records and incomplete release blocks return status 1.

Run `python3 tests/test_package_changelog.py` offline. The suite replaces
the APT call with a test double.
