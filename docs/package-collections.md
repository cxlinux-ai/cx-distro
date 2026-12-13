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

## Tests

```bash
python3 -m unittest tests/test_collection_manager.py
coverage run --source=tools/collection_manager.py -m unittest tests/test_collection_manager.py
coverage report -m
```

The tests use temporary registries and an injected fake package executor, so they never invoke privileged package installation.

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
