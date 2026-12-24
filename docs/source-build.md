# Build a Debian source package

Use `tools/source_build.py` as a normal user on Debian or Ubuntu. It uses
your existing APT source indexes. You need Python 3.10+, apt, dpkg-dev, the
package's build dependencies and a working build toolchain. Enable the
corresponding deb-src entries and refresh their indexes before use. The
helper does not edit sources or install build dependencies.

Only build sources you trust. Debian build rules run code as your user.
Use a disposable build environment and a private local cache.

## Build, inspect and install

```sh
python3 tools/source_build.py hello --jobs 2
python3 tools/source_build.py hello --jobs 2 --install hello
```

The first command picks the highest Debian version in the source index,
downloads the source through APT, checks the descriptor against the index,
unpacks it, runs `dpkg-checkbuilddeps` and builds binary packages using
`dpkg-buildpackage`. A missing dependency stops the build. Review the reported
requirements before adding them to your build environment.

The second command selects a binary **by package name** and simulates the
installation. Repeat `--install NAME` for any additional binaries, including
locally built dependencies. Other dependencies use your configured APT sources.
Review the proposed changes before explicitly enabling installation.

```sh
python3 tools/source_build.py hello --jobs 2 --install hello --apply
```

Only this last form invokes sudo, after the simulation succeeds. Both calls to
APT refuse removals. Building a package does not by itself install it.

Use `source@version` to request an exact version, including any Debian epoch,
for example `hello@2.10-3` if your distribution provides it. The source and
binary names can differ. Pass supported profiles with `--profiles p1,p2`
to both the dependency checker and the builder. Profiles are package-specific.

## Cache

The default is `$XDG_CACHE_HOME/cx/source`, falling back to
`~/.cache/cx/source`. Choose a different directory with `--cache DIR`.
Keep the same options across commands for reuse. The source version and
descriptor hash, architecture, installed package list, jobs, profiles and
common compiler/build variables distinguish entries. A hit still requires
the local source index but avoids another download and compilation.
Cache checksums detect damaged files. If verification fails, inspect the
reported directory and rebuild with a fresh cache. Use a separate cache
after toolchain or environment changes outside those inputs.

## Tests

```sh
python3 -m unittest discover -s tests -p 'test_source_build.py'
bash tests/check-source-build.sh
```

The optional amd64 integration test requires gcc, make, dpkg-dev,
fakeroot and APT. Run it as an unprivileged user. It builds two tiny local
C programs from a temporary source-only repository. Debian versions
`1:1.0` and `2:1.0` have the same binary filename. The test checks both
with APT simulation, installs each with dpkg into its own temporary root,
runs both programs and checks cache reuse with the source archives moved away.
No host packages are installed.
