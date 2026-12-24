# Run two versions of the same Python tool

Use `tools/package_versions.py` for a command-line tool that needs different versions in different projects. Each exact pip package version gets its own virtual environment and dependencies. You can also create separate environments from Python interpreters already on the machine. The utility leaves the system Python, shell startup files and APT packages alone.

Use Python 3.10+ with the matching venv support installed (for example, `python3-venv` on Debian). Run as your ordinary user. From the repository root in a POSIX shell, define a short helper.

```sh
manager="$PWD/tools/package_versions.py"
run_cx_versions() { python3 "$manager" "$@"; }
```

## Install and select a command

The following example installs two versions of the Ruff CLI. By default pip uses its package index. For a disconnected machine, add `--wheelhouse /path/to/wheels` to the install command and supply the wheels for both versions and all their dependencies. Use trusted wheels compatible with the interpreter and platform.

```sh
run_cx_versions install pip:ruff@0.6.8 pip:ruff@0.7.4
run_cx_versions versions pip:ruff
run_cx_versions use pip:ruff@0.7.4
run_cx_versions run pip:ruff -- ruff --version
# ruff 0.7.4
```

The manager reuses the exact pins accepted by the ecosystem installer. It normalizes names such as `My_Linter` and `my-linter` to a single family. Pip installs wheels only. Repeating a completed install reuses the environment without running the installer again. The tool that owns the package may expose a different command name.

## Keep an older project working

```sh
mkdir -p example/src
run_cx_versions project set example pip:ruff@0.6.8
(cd example/src && run_cx_versions run pip:ruff -- ruff --version)
# ruff 0.6.8
(cd example/src && run_cx_versions run pip:ruff@0.7.4 -- ruff --version)
# ruff 0.7.4
```

An explicit version wins, followed by the nearest project directory with a selection for that package, then the user default. Use `run_cx_versions project clear example pip:ruff` to restore inheritance. Project selections live in the user's store, so a checkout cannot change the choice by supplying a project file.

The selected environment's executable directory goes first on the child PATH. Its own interpreter and imports stay separate from the caller's `PYTHONPATH` and `PYTHONHOME`. Use a command installed inside that environment. A missing executable returns an error instead of silently running a global copy. A launched command's exit status is returned to the caller. Only run software you trust. The process retains your normal user permissions.

## Use multiple Python versions

```sh
run_cx_versions install python@3.11 python@3.12
run_cx_versions use python@3.12
run_cx_versions project set example python@3.11
(cd example && run_cx_versions run python -- python --version)
run_cx_versions run python@3.12 -- python --version
```

The manager checks the actual major and minor version before creating each environment. Install the base interpreters separately. Pass `--python /path/to/python3.11` to `install` to choose a specific interpreter. A pip tool environment uses the interpreter running the manager unless you supply this option. An installed tool keeps its interpreter when the Python default changes.

## Preview and apply a migration

```sh
run_cx_versions migrate pip:ruff@0.6.8 pip:ruff@0.7.4
run_cx_versions migrate pip:ruff@0.6.8 pip:ruff@0.7.4 --apply
```

Review the listed directories and default before using `--apply`. It changes only selections pointing at the old version in one SQLite transaction. Both installations remain available. Restore a particular project with `project set` or run an older version explicitly. A migration leaves dependencies, project files and already-running jobs untouched.

The store defaults to `~/.local/share/cx/versions`. To try a separate store, put `--root /path/to/store` before each subcommand. Virtual environment scripts contain absolute paths, so reinstall them if the store moves. Failed setup removes only a newly created environment. A directory left incomplete after an interruption is never selected or silently overwritten.

## Tests

Run `python3 -m unittest discover -s tests -p 'test_package_versions.py'` from the checkout. The tests use temporary stores and simulated child commands. For coverage, run the same discovery command through `python3 -m coverage run --branch --source=tools.package_versions -m unittest discover -s tests -p 'test_package_versions.py'`, then `python3 -m coverage report -m`.
