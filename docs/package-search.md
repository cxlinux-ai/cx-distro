# Find a package in the local APT index

Run from the repository root on Debian or Ubuntu with the system Python 3
and `python3-apt`. No network access, index refresh, install or root privileges
are needed. The results reflect your configured sources and local metadata.
This standalone tool lives next to the other CX package helpers.

```sh
/usr/bin/python3 tools/package_search.py "web server" --limit 3
/usr/bin/python3 tools/package_search.py postgress
/usr/bin/python3 tools/package_search.py "find me a web server without Apache"
/usr/bin/python3 tools/package_search.py "I want to edit photos" --category graphics
/usr/bin/python3 tools/package_search.py "compile c++"
/usr/bin/python3 tools/package_search.py ngnix --remember
/usr/bin/python3 tools/package_search.py --history
```

On an Ubuntu 24.04 index with Universe enabled, the first query ranks
nginx, apache2 and caddy. The second suggests postgresql and also returns
postgis. The third removes names containing apache. A category is an APT
section such as web or graphics, ignoring the component prefix in
universe/graphics. It restricts suggestions too.

Exact names win. Familiar phrases and aliases then promote applications
available in the index. Other results match a name prefix or all keywords
in the name and short description. Shorter names break ties, then alphabetical
order. Each row includes its section and match reason. Names can match even
when the summary is empty.

Single words of 4–64 characters can be corrected by one insertion, deletion,
substitution or adjacent transposition. English phrases use a small local
vocabulary. Words after “without”, “except”, “excluding” or “not” exclude
package names by substring. This does not inspect package dependencies or
guarantee a package will install on the current machine.

Searches are private by default. Only `--remember` writes a query. It keeps
the latest 50 distinct entries in `$XDG_STATE_HOME/cx/package-search.history`
(default `~/.local/state/cx/package-search.history`). Delete the file to reset.
Exit status is 0 on a match or successful history listing and 1 on no match.

## Check the ranking offline

```sh
python3 -m unittest discover -s tests -p 'test_package_search.py'
```

The tests supply their own index and history directory. They work without
APT or a particular distribution's package selection.
