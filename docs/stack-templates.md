# Stack templates

Use Python 3.10+ and PyYAML on a Linux target. Templates are standalone
CX collections. Review a template and its package list before installation.

```sh
python3 tools/stack_templates.py list
python3 tools/stack_templates.py check lamp
```

The list checks installed RAM from Linux MemTotal, free space on the root
filesystem and any required machine architectures. The minimums in the
examples are suggested thresholds. A passing check does not establish
repository availability, account for separate mount points or predict
the exact space required by APT.

| Name | Included development tools |
| --- | --- |
| lamp | Apache, MariaDB, PHP and MySQL bindings |
| mean | Node.js, npm, Express and TypeScript for Angular projects |
| mern | Node.js, npm, Express, React and React DOM |
| devops | Docker, Git, Ansible, curl and jq |
| ml | CPU-based NumPy, pandas, scikit-learn and matplotlib |
| postgres | PostgreSQL server and development headers |

The templates target Debian 13. For MEAN and MERN, configure a MongoDB
service separately and install the application dependencies (including the
MongoDB driver and Angular where applicable) from the project's lockfile.

## Share a custom stack

```sh
python3 tools/stack_templates.py create web git curl nginx \
  --ram 1024 --disk 2048 --arch x86_64 --arch aarch64 --output web.yaml
python3 tools/stack_templates.py check ./web.yaml
```

Share the generated YAML file. Existing files are never overwritten.
Use the [collection format](package-collections.md) without dependencies
on other collections. The optional hardware section looks like this:

```yaml
configurations:
  hardware:
    min_ram_mib: 1024
    min_free_mib: 2048
    architectures: [x86_64, aarch64]
```

Omitting the architecture list allows any machine type. Use the exact
machine names returned by `uname -m`. RAM and disk thresholds are in MiB.

## Install

After review, run `python3 tools/stack_templates.py install ./web.yaml`
or `python3 tools/stack_templates.py install lamp` with permission to use
APT. The tool checks the same file it then passes to the collection manager
in a temporary registry. A failed hardware or manifest check stops before
APT. Installation leaves confirmation to APT.

Run `python3 tests/test_stack_templates.py` to test with simulated hardware
and a recording package runner. The tests do not change installed packages.
