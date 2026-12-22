#!/bin/bash
# SPDX-License-Identifier: BUSL-1.1
# Optional Debian integration fixture. Only the temporary file: archive is indexed.
set -euo pipefail
export LC_ALL=C
ws=$(cd -- "$(dirname -- "$0")/.." && pwd)
if [[ $(id -u) -eq 0 ]]; then echo "Run this test as a normal user" >&2; exit 2; fi
root=$(mktemp -d /tmp/cx-source.XXXXXXXX)
trap 'rm -rf -- "$root"' EXIT
cd "$root"
mkdir -p repo state/lists/partial cache/archives/partial apt.conf.d apt/sources.list.d apt/preferences.d dpkg logs
: > state/status
printf 'deb-src [trusted=yes] file:%s/repo ./\n' "$root" > apt/sources.list
export APT_CONFIG="$root/apt.conf"
cat > "$APT_CONFIG" <<EOF
Dir "$root/";
Dir::State "$root/state";
Dir::State::lists "$root/state/lists";
Dir::State::status "$root/state/status";
Dir::Cache "$root/cache";
Dir::Cache::archives "$root/cache/archives";
Dir::Etc "$root/apt";
Dir::Etc::main "/dev/null";
Dir::Etc::parts "$root/apt.conf.d";
Dir::Log "$root/logs";
Dir::Bin::dpkg "/bin/false";
APT::Architecture "amd64";
EOF
for v in 1 2; do
  mkdir -p repo/"$v"/src/debian/source
  cd repo/"$v"/src
  printf '3.0 (native)\n' > debian/source/format
  cat > debian/control <<EOF
Source: cx-example
Section: utils
Priority: optional
Maintainer: Local Fixture <fixture@example.invalid>
Standards-Version: 4.6.2
Rules-Requires-Root: no
Build-Depends: gcc, make

Package: cx-greet
Architecture: any
Description: test local C binary
EOF
  printf 'cx-example (%s:1.0) unstable; urgency=low\n\n  * Local build.\n\n -- Local Fixture <fixture@example.invalid>  Mon, 01 Dec 2025 12:00:00 +0000\n' "$v" > debian/changelog
  printf '#include <stdio.h>\nint main(){puts("epoch-%s");return 0;}\n' "$v" > greet.c
  cat > debian/rules <<'RULES'
#!/usr/bin/make -f
clean:
	rm -rf builddir debian/files debian/cx-greet.substvars
build-arch build:
	mkdir -p builddir/usr/bin
	gcc greet.c -o builddir/usr/bin/cx-greet
binary-arch binary: build
	mkdir -p builddir/DEBIAN
	dpkg-gencontrol -pcx-greet -Pbuilddir
	dpkg-deb --build --root-owner-group builddir ..
binary-indep build-indep:
RULES
  chmod +x debian/rules
  dpkg-source -b . > "$root/source-$v.log"
  cd "$root"
done
cd repo
dpkg-scansources . > Sources
cd "$root"
apt-get update > update.log
tool="$ws/tools/source_build.py"
for v in 1 2; do
  python3 -B "$tool" cx-example@"$v:1.0" --jobs 2 --cache "$root/builds" --install cx-greet > "$root/build-$v.log" 2>&1 || { tail -18 "$root/build-$v.log"; exit 1; }
  grep -E 'Source: cx-example|^Inst cx-greet|^cx-greet: ' "$root/build-$v.log"
  artifact=$(sed -n 's/^cx-greet: //p' "$root/build-$v.log")
  test "$(dpkg-deb -f "$artifact" Version)" = "$v:1.0"
  dest="$root/stage-$v"
  mkdir -p "$dest/var/lib/dpkg/updates" "$dest/var/lib/dpkg/info"
  touch "$dest/var/lib/dpkg/status"
  dpkg --log="$root/dpkg-$v.log" --root="$dest" --force-not-root -i "$artifact"
  "$dest/usr/bin/cx-greet" | grep -x "epoch-$v"
done
mkdir "$root/withheld"
mv "$root/repo/1" "$root/repo/2" "$root/withheld/"
python3 -B "$tool" cx-example --jobs 2 --cache "$root/builds" --install cx-greet > reuse.log 2>&1 || { cat reuse.log; exit 1; }
grep -E '^Source: |^Cache hit|^Inst cx-greet' reuse.log
grep -q '^Source: cx-example 2:1.0' reuse.log
grep -q '^Cache hit' reuse.log
echo 'PASS: distinct epoch installs into isolated temporary roots and archive-free cache hit'
