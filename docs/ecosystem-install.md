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
