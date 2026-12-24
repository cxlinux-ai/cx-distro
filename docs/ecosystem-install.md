# Install packages from language registries

Use Python 3.10+ and the native tools for the ecosystems you select. The
default command prints a plan without running any package managers.

```sh
python3 tools/ecosystem_install.py npm:express pip:requests gem:rake \
  cargo:ripgrep go:golang.org/x/tools/cmd/stringer
```

Use `--apply` after reviewing a plan in the intended project directory.
For example, in a disposable Node project with an active Python environment:

```sh
python3 tools/ecosystem_install.py --apply npm:is-number@7.0.0 pip:packaging@24.2
```

| Input | Native command |
| --- | --- |
| `npm:@types/node@22.0.0` | `npm install -- @types/node@22.0.0` |
| `pip:packaging@24.2` | The running interpreter executes `-m pip install packaging==24.2` |
| `gem:rake@13.2.1` | `gem install rake --version 13.2.1` |
| `cargo:ripgrep@14.1.1` | `cargo install ripgrep --version =14.1.1` |
| `go:golang.org/x/tools/cmd/stringer@v0.26.0` | `go install golang.org/x/tools/cmd/stringer@v0.26.0` |

Versions are optional. Go uses `@latest` when omitted. For Cargo and Go,
choose packages providing executables. The wrapper accepts registry names
and simple versions. It rejects URLs, local paths, ranges and extra
manager flags. The native tools decide whether a version exists.

The wrapper validates the full input and checks all required executables
before installation. Missing tools, unavailable pip or invalid arguments
return 2. An install failure returns 1 and stops the plan. Earlier installs
remain in place. Each tool inherits the working directory, environment,
registry settings, permissions and normal install behavior, including
lifecycle scripts and lockfile changes. Review the packages and use
isolated environments where appropriate. The wrapper never invokes sudo.

Run `python3 tests/test_ecosystem_install.py` for the offline tests. They
use a recording runner and need no language package managers.

## Recover a failed pip install

For a CX tool shipped as wheels, stage one pinned package and its dependencies
in a fresh virtual environment. Use Linux, Python 3.10+ with venv, and pip
22.3+ on the host. Choose a private release directory per tool and trusted
wheel directories containing the full dependency set. Review the wheels,
including dependency references, first. This does not sandbox package code.

```sh
python3 tools/ecosystem_install.py pip:packaging@24.2 \
  --recover-to "$HOME/.local/share/cx/packaging" \
  --wheelhouse /srv/releases --fallback-wheels /srv/backup
```

The preview creates nothing. Repeat with `--apply` to install. Use
`$HOME/.local/share/cx/packaging/current/bin/python` or the scripts in
that bin directory. Normal installs without these options are unchanged.

* Missing dependency or failed dependency check — pip resolves again in a
  clean environment from the optional backup. The sources are never mixed.
* Interrupted read or damaged archive — retry once without a cache, then
  try the backup if supplied. All attempts keep the requested version.
* Disk, permission or unknown error — stop immediately and report failure.
  Correct the local problem before retrying.

Each pip command has a two-minute timeout. pip uses `--no-index` and wheels
only. A directory lock prevents simultaneous updates. After install and
`pip check` succeed, an atomic symlink switch activates the new environment.
Failed attempts discard their staging directories, leaving the old release
active. On a first install failure there is no active release.

If the backup worked, the next run with the same pin and directory pair
tries it first. Changing the pin resets this preference. The active
environment records only the package, directory paths and source choice.
Keep earlier releases while processes depend on them. Remove unused
releases manually after checking which directory `current` points to.

Run `python3 tests/test_pip_recovery.py` to exercise recovery, including
an offline installation with a missing dependency and a broken upgrade.
