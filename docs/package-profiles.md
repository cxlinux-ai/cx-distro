# Package installation profiles

A profile is a named, versioned list of desired APT packages. Use Python
3.10+ and PyYAML. The tool reuses the collection schema, semantic version
ordering, pin conversion and dependency checks. The default profile store
is `~/.local/share/cx/profiles`. Pass `--store PATH` before the command
to work in another directory.

## Try two profiles without installing packages

```bash
store=$(mktemp -d)
profile() { python3 tools/package_profiles.py --store "$store" "$@"; }
profile create dev git g++ nodejs
profile create prod nginx curl
profile switch dev
profile active
profile diff dev prod
profile switch prod
profile list
```

A switch validates the plan and prints the change in desired packages.
Lines beginning with `-` show packages leaving the profile. A change of
pin appears as a removal and an addition. The switch saves a resolved
snapshot, so creating another version leaves the active set unchanged.

```bash
profile create dev git g++ nodejs npm --version 1.1.0
profile diff dev@1.0.0 dev@1.1.0
profile switch dev@1.0.0
profile export dev@1.1.0 "$store/dev.yaml"
python3 tools/package_profiles.py --store "$store/other" import "$store/dev.yaml"
```

An unqualified name picks the newest version. Create a new version to
edit a profile. Exports carry the name, version and resolved packages.
Import rejects dependencies on other profiles and existing versions.

## Optional installation

To install the target before activating it, use `switch prod --install`
in a shell authorized to run APT. Confirm the proposed transaction in
APT. The tool passes the full target to `apt-get --no-remove install` so
APT computes the required updates against the actual machine, including
after a profile-only switch. A package pin such as `name@1.2-3` requests
that exact version. The tool never requests a purge of packages from
the previous profile. APT failure leaves the previous profile active.
Switching profiles does not roll back changes already made by APT.

Run `python3 tests/test_package_profiles.py` for the offline tests. They
exercise file operations in temporary stores and substitute a test runner
for APT.
