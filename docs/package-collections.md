# Package collections

Package collections are shareable YAML manifests for installing a related, versioned set of Debian packages. The manager validates every manifest before it mutates the system, resolves collection-to-collection dependencies in topological order, and installs each package once.

## Definition format

```yaml
collection: data-science-stack
version: "1.2.0"
description: Complete data science environment
packages:
  - python3
  - jupyter-notebook
  - python3-pandas
dependencies:
  - base-development@>=1.0.0,<2.0.0
configurations:
  jupyter:
    port: 8888
```

`collection` must be a simple name. `version` uses semantic `MAJOR.MINOR.PATCH`. `packages` is a non-empty list; package pins may use `name@version`, which is translated to APT's `name=version` form at install time. `dependencies` is optional and accepts `name`, exact versions, or comma-separated `>=`, `<=`, `>`, `<`, and `=`/`==` constraints. `configurations` is preserved as collection metadata for higher-level consumers; the package installer does not write arbitrary application configuration files.

## Use

```bash
# Validate a file before importing it
python3 tools/collection_manager.py validate collections/examples/base-development.yaml

# Import versions into the local collection registry
python3 tools/collection_manager.py import collections/examples/base-development.yaml
python3 tools/collection_manager.py import collections/examples/data-science-stack.yaml

# Inspect the dependency/install plan without changing the machine
python3 tools/collection_manager.py plan data-science-stack

# Install the resolved package set through apt-get
sudo python3 tools/collection_manager.py --store "$HOME/.local/share/cx/collections" install data-science-stack --yes

# Export the resolved version for sharing
python3 tools/collection_manager.py export 'data-science-stack@>=1.0.0,<2.0.0' ./data-science-stack.yaml
```

The default registry is `~/.local/share/cx/collections`. Override it with `--store PATH`, which also makes tests and CI fully unprivileged.

## Version and dependency behavior

When a dependency omits a version, the newest imported version is selected. A constraint selects the newest imported version satisfying all comma-separated comparisons. Circular dependencies, missing dependencies, unsafe package entries, duplicate packages/dependencies, unknown manifest fields, and invalid versions fail before `apt-get` is invoked.

## Optional recommendations after install

Recommendations are off by default. Enable them for a successful collection install with `--recommendations low`, `normal` or `high` to display up to one, three or five packages. Select `--context dev` for development tools, `--context server` for server companions or leave the context at `general`.

For example, after importing `base-development` as shown above, run this command on a machine where you intend to install that collection.

```bash
sudo python3 tools/collection_manager.py --store "$HOME/.local/share/cx/collections" \
  install base-development --recommendations normal --context dev
```

If Git and curl are in the collection and the related tools are available but absent, a first run can look like this.

```text
installed 2 packages from base-development
Recommended packages:
  - git-doc (offline Git documentation)
  - git-lfs (large file support)
  - jq (inspect JSON responses)
Install recommendations? [y/N or listed package names]: git-doc jq
```

- Press **Enter** to skip once. An explicit `n` or `no` hides the displayed packages in that context in future runs.
- Type listed names separated by spaces to select just those packages. In this example, `git-lfs` stays undecided. An unlisted name cancels the entire selection.
- Type `y` or `yes` for all listed packages. The tool first simulates the exact selection together with `apt-get --simulate install --no-remove`. If the plan succeeds, it runs `apt-get install --no-remove` for that selection. Only a successful install boosts those names in the same context.
- With `--yes`, redirected input or output, or `DEBIAN_FRONTEND=noninteractive`, the tool can display suggestions but never prompts or installs extras. A failure in this optional step does not change the result of the original install.

### Local history and ranking

Each opted-in run records the distinct base package names in the successfully requested collection plan, including its dependencies. This is local history of requests, so a package may already have been installed. The tool keeps the latest 100 plans and the last explicit choices by context in `~/.local/state/cx/recommendations.sqlite3`. This path belongs to the account running the command, typically root under `sudo`. To reset learning, remove that one file while the tool is idle. Turning recommendations off stops both recording and suggestions.

Packages that appeared alongside a current package earn one point per earlier plan in the same context, up to six. For example, after recording a development plan with `git` and `make`, a later development plan with `git` can suggest `make` if it is now absent. Server plans do not inherit this pairing. A built-in general relationship adds three points and a matching development or server relationship adds five. For example, `python3` can suggest `python3-dev` in a development context or `gunicorn` on a server.

When neither history nor built-in hints yield candidates, the tool checks the local APT metadata for up to 64 source packages. A plain `Recommends` entry adds two points and a plain `Suggests` entry adds one. Alternatives and version constraints are skipped. A previous acceptance adds eight points. Ties use package name order.

The tool excludes current and declined packages. It checks up to 64 candidates with `apt-cache policy` and keeps only packages with an available candidate and no installed version. APT still resolves dependencies and checks the final install.

### Optional local model

The default ranking works offline with Python and the local APT cache. To rerank candidates, install [langchain-ollama](https://docs.langchain.com/oss/python/integrations/chat/ollama) in the interpreter running the command and specify a model you already have locally. For example, append `--ollama-model llama3.2` to the command above if that model is installed. Use a local model and disable any external tracing for private installations.

The client uses `http://127.0.0.1:11434` and sends the context and up to ten eligible package names for ordering. It disables LangSmith tracing during the request. The prompt omits the underlying transactions and choices. The response must contain the same names exactly once. An invalid answer, missing library or unavailable service leaves the local order in place.

Other Python installers can call the helper **after** their primary transaction succeeds.

```python
from tools.package_recommendations import after_install

after_install(["nodejs"], context="dev", level="normal", interactive=False)
```

## Tests

Run from the repository root with PyYAML installed. The tests use temporary registries and simulate APT and the optional model. The coverage commands also require the Python `coverage` package.

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
python3 -m coverage run --branch --include='*/tools/collection_manager.py,*/tools/package_recommendations.py' -m unittest discover -s tests -p 'test_*.py'
python3 -m coverage report -m
```

## Migrate an existing inventory

`tools/migrate_packages.py` uses Python 3.10+, PyYAML and the existing
APT dependency optimizer. It reads an exported inventory and one or more
local CX target indexes. It never invokes a package manager. Use the same
architecture and release for all target indexes in one run.

### 1. Export on the source system

Choose one input. Prefer a list of explicitly requested packages so that
APT can select its own libraries on the new system.

| Source argument | Export command |
| --- | --- |
| `apt` | `apt-mark showmanual > inventory.txt` |
| `dpkg` | `dpkg --get-selections > inventory.txt` |
| `rpm` or `yum` | `rpm -qa --qf '%{NAME}\n' > inventory.txt` |
| `dnf` | `dnf repoquery --installed --qf '%{name}' > inventory.txt` |
| `pacman` | `pacman -Qqe > inventory.txt` |
| `brew` | `brew leaves > inventory.txt` |

All formats except dpkg expect one package name per line, without versions
or table headers. For dpkg, only `install` and `hold` entries are included.
Review hold warnings. Version pins and holds are system-specific and do
not carry over. Use explicit mappings for architecture suffixes, taps
and versioned formula names.

### 2. Preview against a target index

From the checkout, preview a Homebrew inventory containing `python@3.12`.
Adjust the mapping to match the target release.

```bash
python3 tools/migrate_packages.py brew inventory.txt --index ./Packages.gz \
  --map python@3.12=python3,python3-venv
```

Unmapped names must be valid Debian package names. Repeat `--map` for
other translations, for example `--map httpd=apache2` for an RPM inventory.
Check that same-name packages serve the same purpose on both systems.
The preview reports selected roots and dependencies, including providers
of virtual packages. A missing dependency or package conflict returns 1
and prevents export. Invalid input or file errors return 2.

### 3. Translate selected settings and write a new collection

Optionally prepare a small INI file with only the settings to transfer.
For example, given `old.ini` containing a section `[web]` and `Port=8080`:

```bash
python3 tools/migrate_packages.py brew inventory.txt --index ./Packages.gz \
  --map python@3.12=python3,python3-venv --name workstation \
  --ini old.ini --setting web.Port=server.port --output workstation.yaml
python3 tools/collection_manager.py validate workstation.yaml
```

Only explicitly mapped, case-sensitive keys are copied. The example saves
`configurations.server.port` as the string `"8080"`. Values are plain text,
so leave out credentials. The manager keeps this metadata for review and
does not apply settings to live services. Omit both INI flags for a
package-only migration.

The manifest lists resolved root packages once. Transitive dependencies
are left to APT at install time and may change if the live repository differs
from the preview index. Review the YAML before importing it. Existing files
are never overwritten. Run `python3 tests/test_migrate_packages.py` for the
offline regression suite.
