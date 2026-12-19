# Build a Debian source package

Use `apt/scripts/build-source.py` when the source is available from your Debian archive but the binary you need is missing. It runs from this checkout using Python 3.10+ and Debian's native packaging tools. No Python packages are required.

## Prepare a build environment

Build as a regular user in a disposable Debian environment. Package build rules run code, and installing a binary can run maintainer scripts as root. Use trusted repositories and review changes before installing. The tool does not sandbox a build.

Enable matching `deb-src` entries for your configured distribution. Check that APT can see the exact **source** package name, which can differ from the binary name. For example, on Debian 12:

```sh
sudo apt-get update
apt-cache showsrc --only-source hello
sudo apt-get install build-essential dpkg-dev fakeroot
apt-get --simulate build-dep --only-source hello
# Review the proposed dependency changes first.
sudo apt-get build-dep --only-source hello
```

## Build and inspect

```sh
python3 apt/scripts/build-source.py hello --jobs 2
# Use an exact Debian version when needed, including the epoch and revision.
python3 apt/scripts/build-source.py hello@2.10-3 --jobs 2
```

APT downloads the source descriptor and its archives into a temporary directory. `dpkg-source` checks the archives, then the tool checks the unpacked source name and any version pin. `dpkg-checkbuilddeps` reports missing dependencies or conflicts before compilation. No dependencies are installed automatically.

`--jobs` sets build parallelism (default 1). For packages supporting build profiles, repeat `--profile NAME` to apply the same profiles to dependency checking and `dpkg-buildpackage`. The default builds unsigned binary packages and prints their absolute paths.

## Install a selected output

```sh
# This still builds on a cache miss. Only the install is simulated.
python3 apt/scripts/build-source.py hello --jobs 2 --install hello --simulate
# Request one binary by package name after reviewing the simulation.
python3 apt/scripts/build-source.py hello --jobs 2 --install hello
hello
```

Only an explicit install uses `sudo`. APT resolves runtime dependencies and refuses removals. Other verified outputs from this build are provided as trusted local candidates via `--with-source`. For example, if `demo` depends on `demo-common`, APT can install both even when the archive has no matching binary. It will not request an unrelated `demo-doc` package just because it was built. A missing or ambiguous binary name stops before installation. APT may install a package without a prompt. Run the simulation first and pin the version if it could change between runs.

## Cache and tests

The default cache is `~/.cache/cx/source-builds`. Choose a private, user-owned directory with `--cache-dir PATH`. A cache hit skips compilation after fetching and checking the source. The key includes the source descriptor, architecture, installed package versions and states, jobs, profiles and common build environment flags including `SOURCE_DATE_EPOCH`. Installing packages can therefore invalidate the next build.

Only complete builds enter the cache. Concurrent builds of the same key can reuse the first complete entry after rechecking its contents. If the set of binary files or their SHA-256 digests change, the tool stops. Inspect the entry or select a new cache directory. These checks detect accidental damage. They cannot establish trust in a cache provided by someone else or account for every external change to a build environment.

Run the offline tests without privileges or network access. When Debian tools are available, a resolver test creates three tiny fixture packages with no scripts. It uses an empty package database and only runs APT in simulation mode.

```sh
python3 tests/test_build_source.py
python3 -m coverage run --branch tests/test_build_source.py
python3 -m coverage report --include='*/build-source.py' --fail-under=81
```
