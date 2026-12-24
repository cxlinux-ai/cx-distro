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

## Plan several stacks

The `plan` command previews built-in templates in request order. It uses the
same manifest checks, hardware thresholds and package version checks as the
other stack tools. It never calls APT, writes a profile or saves a conversation.

```sh
python3 tools/stack_templates.py plan "React and Angular, then PostgreSQL"
python3 tools/stack_templates.py plan "Docker and a web app, then a database" --interactive
python3 tools/stack_templates.py plan "Docker and a web app, then a database" \
  --reply mern --reply postgres
```

The first example requests 12 packages across three templates. Node.js, npm
and Express are shared, so the combined preview lists nine distinct packages.
In the interactive example, choose `mern` and `postgres` at the two prompts.
Add another goal to the same plan or press Enter to finish. The last command
replays those choices without prompting. Use `skip` to omit a goal.

Separate goals with a comma, “and” or “then”. The planner matches English
keywords to **whole templates**. Check the entire package list before choosing
what to install. A request for a GPU ML setup needs an explicit decision on
the CPU-only alternative. For example, `"PostgreSQL or GPU ML" --reply postgres`
selects only the database. Choosing `ml` instead triggers a second question
about the CPU limitation. Confirm the stack by name again or choose `skip`.

Version requests such as `"PostgreSQL 15"` also require a decision. The
planner cannot pin version 15. Replying `postgres` accepts the template's
package versions. The planner cannot exclude individual packages either.
Each stack must fit the machine individually.
The checks do not estimate combined download or installed size.

An optional local model can suggest a template for an unfamiliar phrase.
For example, with a local Ollama model already available, run

```sh
python3 tools/stack_templates.py plan "a relational data store with libpq support" \
  --model llama3.2:3b --interactive
```

Only `--model` enables requests. It sends unmatched phrases and built-in
descriptions to the OpenAI-compatible chat endpoint on `127.0.0.1:11434`
(`--port` overrides the port). Use a trusted local server and model. The tool
supplies no credentials and downloads no models. The model may suggest a
wrong stack, so every suggestion needs a choice by name. Unavailable or
malformed responses fall back to the regular question. Only validated
local templates can contribute packages.

The exit status is 0 for a complete preview, 2 for a pending question or
invalid command syntax, and 1 for a failed check or invalid choice.
Run `python3 -m unittest discover -s tests -p 'test_stack*.py'` to test
the planner and stack commands offline.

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
