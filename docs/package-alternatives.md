# Find an alternative package

Run this read-only helper with Debian or Ubuntu's system Python, `python3-apt`,
and the machine's existing APT indexes. It runs without sudo and never runs
an install, changes package selections or updates the indexes.

```bash
/usr/bin/python3 tools/package_alternatives.py apache-server
/usr/bin/python3 tools/package_alternatives.py apache-server --with-package curl
/usr/bin/python3 tools/package_alternatives.py mail-transport-agent --with-package postfix-pcre
```

Use `--with-package` once per companion. `name=version` keeps an exact pin
in the simulation. For example, two mail providers might be installable on
their own, while only one works with a particular mail plugin.

An example on Ubuntu 24.04 with `curl` in the plan (versions and counts
depend on the machine):

```text
apache-server is unavailable for this plan. APT simulation passed for:
apache2=2.4.58-1ubuntu8.19 (candidate, provides httpd)
  Apache HTTP Server | unrated | 10 installs/upgrades
```

### Read the results

- APT resolves the requested name first. A working exact request needs no
  replacement. `apache-server` and `web-server` map to Debian's `httpd`
  capability. `mail-server` maps to `mail-transport-agent`.
- A package may have advertised a capability only in an older version.
  Each result must still provide it in the **specific installed or candidate
  version shown**. Keeping an installed version is a separate choice from
  upgrading it. Every proposed version must pass `apt-get --simulate
  --no-remove install` with all the companions. The count covers the full
  simulated plan, including dependencies and companion packages.
- If there is no provider list, common names and spelling suggestions can
  help with a missing package. A similar name alone makes no promise of
  equivalent functionality. Read the package summary and check the target's
  requirements before making a change.
- Use `--ratings team.json` to supply your own ratings. The JSON maps each
  package name to a number from 0 to 5. For example, a local file could
  contain `{"nginx": 4.5, "apache2": 4}`. Missing scores stay unrated.
  The default ordering favors keeping installed versions, relevant names,
  higher local ratings and smaller plans.

### Optional local model

```bash
/usr/bin/python3 tools/package_alternatives.py apache-server \
  --model YOUR_INSTALLED_MODEL --goal "reverse proxy with a small footprint"
```

Only `--model` enables a request to Ollama on 127.0.0.1 port 11434. It
receives the goal, package versions, match reasons, summaries and change
counts. A model can promote a verified result. A different version, an
unknown name, invalid output or an offline model leaves the ordering
unchanged. No model is downloaded.

Exit status is 0 for a working request or a list of alternatives, 1 for no
compatible options, and 2 for an input or tool error. Resolver simulations
check package dependencies against local indexes. They do not verify archive
availability or application-level compatibility.

Run the offline tests with
`python3 -m unittest discover -s tests -p test_package_alternatives.py`.
