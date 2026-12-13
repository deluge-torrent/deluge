# Release Checklist

## Pre-release

- Update [translation] `po` files from [Launchpad] account.
- Changelog is updated and release date is added (see the Changelog section below).
- Docs [release notes] are updated.
- Check the Ubuntu release in the [support policy] is still the oldest LTS in
  standard support, and update it if not.
- Tag release in git and push upstream e.g.

      git tag -a deluge-2.0.0 -m "Deluge 2.0.0 Release"

## Release

- Create source and wheel distributions:

      python setup.py sdist bdist_wheel

- Upload to PyPi (only accepts `tar.gz`):

      twine upload dist/deluge-2.0.0.tar.gz dist/deluge-2.0.0-py3-none-any.whl

- Calculate `sha256sum` for each file e.g.

      cd dist; sha256sum deluge-2.0.0.tar.xz > deluge-2.0.0.tar.xz.sha256

- Upload source tarballs and packages to `ftp-osl.osuosl.org`.

  - Ensure file permissions are global readable: `0644`
  - Sub-directories correspond to _major.minor_ version e.g. all `2.0.x` patch
    releases are stored in `source/2.0`.
  - Change release version in `version*` files, create a new version file for
    any major releases.
  - SSH into OSUOSL FTP site and run `trigger-deluge` to sync files.

- Create packages (Ubuntu, Windows, OSX).
  - Ubuntu: <https://code.launchpad.net/~deluge-team/+recipe/stable-releases>
    - Ensure launchpad git repo has sync'd to get latest version
    - Update version in recipe (reset any dash number to 0)
    - Check for new distribution series needing selected.
    - Request build for selected series.

## Post-release

- Update with version, hashes and release notes:
  - Publish new docs version on [ReadTheDocs].
  - [Wikipedia]
- Close Trac milestone and add new milestone version for future tickets.
- Ensure all stable branch commits are also applied to development branch.

## Changelog

`CHANGELOG.md` lists notable changes for users, packagers and plugin authors.
It follows [Keep a Changelog] but groups changes by component, not by type.

### Drafting

Go through every commit since the last release, and its pull request if it has
one:

    git log --no-merges --reverse --stat deluge-X.Y.Z..develop

Read the diff when the subject could hide a user-visible change, such as a
dependency, Python version or installer change.

Include:

- New features and options.
- Bugs fixed that a user could hit.
- Changed behavior or defaults.
- Removals and changed requirements.
- Anything that breaks plugins or API clients.

Leave out tests, CI, linting, typing, internal refactors, developer docs, and
fixes for bugs that only existed in unreleased code, as users never had them.
Combine commits that make one change, and compare requirements with the last
release, not with intermediate commits.

### Layout

Add entries under `## [Unreleased]` using only these headings, in this order,
and omit any that are empty.

1. `### Breaking changes`: anything that can break an existing setup.
2. `### Security`
3. `### Deprecated`
4. `### Core`, `### GTK UI`, `### Web UI`, `### Console UI`, `### UI library`
5. `### Plugins`: the plugin system and changes for plugin authors.
6. `### <Name> plugin` for each bundled plugin, such as `### Scheduler plugin`.
7. `### Packaging`: dependencies and installers.

List each entry once. If it goes under one of the first three headings, name
the component in the line and do not repeat it under the component.

Write each entry as one short line saying what a user will notice, not how it
was done. In component sections, start each entry with `Add`, `Change`, `Fix`
or `Remove`, and group entries in that order. End with the issue or PR number
as `(#123)` when there is one.

### Security fixes

List every security fix that is in the code under `### Security`. Say what was
fixed and who was affected, not how to exploit it. Add the advisory or CVE ID
when there is one.

### Releasing

Rename `## [Unreleased]` to `## X.Y.Z (YYYY-MM-DD)` and add a new empty
`## [Unreleased]` above it.

[keep a changelog]: https://keepachangelog.com/en/1.1.0/
[readthedocs]: https://deluge.readthedocs.io
[wikipedia]: http://en.wikipedia.org/wiki/Deluge_%28software%29
[launchpad]: https://translations.launchpad.net/deluge
[translation]: ../../contributing/translations.md
[release notes]: ../../releases/index.md
[support policy]: ../../depends.md#support-policy
