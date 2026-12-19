# Recover an APT install

Use `apt/scripts/recover-install.py` on a dedicated Debian test system with Python 3.10+, APT and dpkg. It handles **new packages only**. Use a disposable machine or take a system snapshot first. Do not run other package managers concurrently.

## Preview, then apply

```sh
python3 apt/scripts/recover-install.py hello
# Review the candidate packages. On Debian 12 an exact pin might look like this.
sudo python3 apt/scripts/recover-install.py hello=2.10-3 --apply
```

The default command reads the package database and simulates installation using the existing lists. It does not download packages, elevate privileges or write learning state. A temporary APT configuration clears installation success hooks for simulations, including no-change virtual package resolutions. Normal hooks remain enabled for real operations. A stale cache can cause a preview to fail. Review the package and sources before applying.

`--apply` authorizes noninteractive installation of the target and its new required dependencies. It also authorizes a guarded attempt to undo new packages on failure. Every install phase excludes suggestions and recommendations, including section-specific recommendations. A refresh may change the proposed versions. Pin the target to require a specific version. A matching existing target is a no-op.

Use a trusted, administrator-managed alternative list for the same distribution and suite if one is available. Configure it with a signed archive and the appropriate `Signed-By` key. Supply a nonempty, root-owned `.list` or `.sources` regular file up to 1 MiB. The tool rejects symlinks, group or other write access and explicit `Trusted`, `Allow-Insecure`, `Allow-Weak` and `Allow-Downgrade-To-Insecure` settings. It stages a private copy of the checked file for that attempt. Keep the system's normal APT authentication checks enabled.

```sh
sudo python3 apt/scripts/recover-install.py hello --apply --fallback /etc/apt/backup.sources
```

## Recovery decisions

| Symptom | Response |
| --- | --- |
| Missing candidate or unsatisfied dependencies | Fetch fresh lists and ask APT to solve the full plan again. |
| Network failure or hash mismatch | Discard partial downloads and retry with fresh lists and a clean archive directory. |
| Second recoverable failure | If supplied, try the alternate sources alone in a third workspace. |
| Trust failure, lock, insufficient space or unknown error | Stop. Check the archive signatures, lock holder or available storage before retrying. |
| A maintainer script, package install or final audit fails | Compare dpkg state with the baseline. Never rerun the failing installation automatically. |

Each strategy runs at most once. Refreshes use separate lists and do not replace the system's package lists. After a recoverable failure using existing lists, an empty `/var/lib/cx-install-recovery/NAME.refresh` marker makes attempts for this package start with a refresh for the next 24 hours. Removing that package's marker restores the original order. No credentials, source URLs or raw command output go into this state.

## Rollback boundaries

The script checks `dpkg --audit`, reads package names, architectures, versions and states, previews the plan and downloads the packages before applying it. It rejects plans that would remove, replace or reconfigure an existing package. It checks for changes to the plan and baseline again before installing without further downloads.

On failure, rollback is limited to packages newly present at the versions in the plan. It simulates a targeted `dpkg --purge` first, checks state again, then verifies the baseline and audit after removal. It never forces removal or runs a global repair. If state is ambiguous or removal fails, stop and inspect `dpkg --audit` and the system package logs manually.

These checks cover package state. Maintainer scripts can change files, services and external systems. Power loss, concurrent changes and failed maintainer scripts can still require restoring a snapshot. Use the tool only with trusted packages.

## Offline tests

```sh
python3 tests/test_recover_install.py
python3 -m coverage run --branch tests/test_recover_install.py
python3 -m coverage report --include='*/recover-install.py' --fail-under=81
```

The Linux tests use a fake package manager and temporary state. The final two commands require coverage.py.
