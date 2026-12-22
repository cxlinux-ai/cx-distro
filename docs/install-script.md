# Replay an APT installation plan

Run the generator on a machine with Python 3.10+ and PyYAML. Copy the output
to another Debian or Ubuntu host. It needs Bash and APT, not this checkout.
Review the file before running it. The generator refuses to overwrite a file.

```bash
python3 tools/install_script.py --history /var/log/apt/history.log.1.gz \
  --history /var/log/apt/history.log setup.sh
bash setup.sh --test
# After reviewing the simulation, as an operator with install privileges
bash setup.sh --apply
```

Supply **existing logs in chronological order**, oldest first. One log works
too. For a completed transaction like

```text
Start-Date: 2026-04-05  12:32:00
Install: curl:amd64 (8.5.0), libcurl4:amd64 (8.5.0, automatic)
End-Date: 2026-04-05  12:33:00
```

the script requests only `curl:amd64`. APT chooses the dependencies for the
target. Explicitly requesting every library would convert automatic packages
into manual ones. Later removals and purges drop the corresponding package
and architecture from the plan. Failed and incomplete transactions are
ignored. Raw command lines and local paths are never replayed.

This recreates the requested package set visible in the supplied logs. It
doesn't replay removals on the target, reconstruct `apt-mark` changes, add
repositories or force historic versions. Existing installs are left in
place. Review candidate versions and dependency choices in the simulation.

## Use an imported CX collection

```bash
python3 tools/collection_manager.py --store ./store import collections/examples/base-development.yaml
python3 tools/install_script.py --store ./store --collection base-development dev.sh
bash dev.sh
```

The existing collection planner resolves collection dependencies and checks
version conflicts. Explicit `name@version` requirements become APT
`name=version` arguments. Existing packages won't be upgraded.

## Offline transfer

Use a connected staging host with the **same architecture, repositories,
package indexes and starting package state** as the target. The cache holds
the archives APT needs from that starting state. It does not include package
indexes. Local file repositories may serve packages directly without copying
them into the cache.

```bash
mkdir -p archives/partial
bash setup.sh --stage ./archives
# Copy setup.sh and the entire archives directory to the offline host.
bash setup.sh --offline ./archives --test
bash setup.sh --offline ./archives --apply
```

The preview runs APT's resolver. Offline mode also checks which archives APT
would still fetch. If any are missing it stops before applying changes. A
complete preview is not an integrity check or a guarantee that package
configuration will succeed. The offline install disables downloads. Resolver
errors propagate to the caller and package removals are disallowed.

## Output formats and templates

```bash
python3 tools/install_script.py --format powershell --history history.log setup.ps1
pwsh -File setup.ps1 --test
python3 tools/install_script.py --format ansible --history history.log setup.yml
ansible-playbook -i inventory setup.yml
# To install after review, add --become -e cx_apply=true.
printf '%s\n' '# Analytics workstation' '{{install}}' > team.tmpl
python3 tools/install_script.py --template team.tmpl --history history.log team.sh
```

PowerShell Core on Linux passes the same options to Bash. The Ansible play
runs the same APT plan on each target, previewing by default. Templates are
trusted Bash code with exactly one `{{install}}` line. Keep any custom lines
safe to run in preview mode too. Run the focused tests with
`python3 -m unittest discover -s tests -p test_install_script.py`.
