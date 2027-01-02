# Changelog

All notable changes to this project will be documented in this file.

It follows the principles of [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), but groups changes by component rather than by type. Versions follow [Intended Effort Versioning (EffVer)](https://jacobtomlinson.dev/effver/).

## [Unreleased]

### Breaking changes

- Remove support for Python 3.9 and older (requires Python >= 3.10).
- Remove support for libtorrent older than 1.2.19 (requires libtorrent >= 1.2.19).
- Remove 32-bit Windows installers.
- Remove console `rm -c`, which clashed with `--config`. Use `rm -y`. (#299)

### Security

- Restrict daemon plugin upload, scan, enable, and disable RPCs to administrator accounts. (#524)
- Require login for Web UI file uploads. (#525)
- Bound compressed daemon RPC message expansion to prevent memory exhaustion. (#526)
- Fix cross-site scripting (XSS) in Web UI Status tab. (#4024)
- Fix infinite loop on negative string lengths and enforce a maximum nesting depth in bencode. (#499)
- Fix plain-text passwords from older auth file entries being written to the daemon log. (#522)
- Stop sending account passwords and password hashes to clients in `core.get_known_accounts`.

### Deprecated

- Console `rm --remove_data`. Use `rm --remove-data`.
- Plugin authors should migrate from `pkg_resources` to `importlib.resources`. (#501)

### Core

- Add support for Windows network interface "nice names" (e.g. Ethernet, Wi-Fi). (#473)
- Add SSL torrents support for secure peer-to-peer connections (see [libtorrent docs](https://libtorrent.org/manual-ref.html#ssl-torrents)).
- Add option to announce to trackers in all tiers, as uTorrent does. (#1395)
- Add libtorrent 2.1 compatibility and fix libtorrent deprecation warnings. (#4030, #4036)
- Add `All` filter to the Owner filter category. (#520)
- Change password storage to scrypt hashes. Plain text passwords still work. (#2442)
- Change `core.update_account` to keep the current password when it is blank.
- Change Deluge deprecation warnings to go to the log instead of stderr. (#4014)
- Change `core.set_config` to validate the listen and outgoing interfaces. Invalid values are not set and are returned with an error message. (#3540)
- Change status diffs to include plugin status fields so unchanged plugin values are not resent on every poll. (#518)
- Fix large torrents being lost on daemon restart. (#483)
- Fix auth file accounts with a named level, such as `ADMIN`, being ignored.
- Fix torrent updates stopping after a failed torrent add. (#521)
- Fix removed torrents getting stuck until a daemon restart. (#516)
- Fix daemon sometimes hanging on shutdown.
- Fix new torrents having a creation date off by the local timezone offset. (#4009)
- Fix daemon crash (SIGSEGV) in alert polling by replacing the alert-poller thread with `set_alert_fd`. (#4023)
- Fix client status cache desync and multi-client session race in status diffs. (#4020)
- Fix error when looking up IPv6 peers with an IPv4-only GeoIP database and remove noisy tracebacks when a torrent is removed during status polling. (#506)
- Fix skipped files being downloaded when first and last pieces are prioritized. (#4043)
- Fix daemon stalls on tracker replies by deferring scrape checks to the next state update. (#538)
- Fix slow startup time (especially in Console UI) caused by `inspect.stack()` in `overrides()`. (#511)
- Fix daemon stalls when viewing Peers/Files tabs or moving torrents by fetching slow status keys off the reactor thread. (#537)
- Fix compatibility with libtorrent builds that exclude deprecated APIs (e.g. libtorrent 2.1.3).

### GTK UI

- Fix passwords being ignored in dialogs such as Tray Password and Connection Manager.
- Fix editing an account resetting its password to the username.
- Fix preferences unsupported by an older daemon. They are now disabled.
- Fix preferences not saving when connected to an older daemon.
- Fix UI freeze on Wayland when opening the path chooser completion or stored paths popups. (#531)
- Fix thin client checking interfaces on the local machine instead of the daemon's. (#3540)
- Fix UI translations not loading on Windows and macOS. (#530)
- Fix main window restoring off-screen when saved y-position is -32000. (#4041)

### Web UI

- Change polling to send only changed torrent fields per browser tab, reducing bandwidth. (#539)
- Change date formatting to use the browser's system locale. (#480)
- Fix daemon connections leaking on reconnect, which could stall the daemon. (#534)
- Fix no error being shown for an invalid interface in preferences. (#3540)
- Fix preferences unsupported by an older daemon. They are now disabled.
- Fix blank torrent rows when scrolling on high-DPI displays or zoomed browsers. (#4037)

### Console UI

- Add `rm -y` as the short form of `--confirm`.
- Add `-f`/`--onlyfiles` option to `info` command to list full file paths. (#449)
- Fix `pause *` and `resume *` never returning. (#513)
- Fix chained commands not finding a just-added torrent.
- Fix preferences checking interfaces on the local machine instead of the daemon's. (#3540)
- Fix `config --set` reporting success for an invalid interface. (#3540)
- Fix `info --state` crashing. (#4042)

### Plugins

- Add `pkg_resources.resource_filename` fallback so older plugins work without setuptools. (#4014)
- Change plugin loading to use `importlib` instead of `pkg_resources`. (#501)
- Change plugin component names to lowercase. Matching ignores case. (#501)
- Change built-in plugins packaging format from `.egg` to `.whl`. (#4025)

### Execute plugin

- Fix daemon stalls under heavy disk I/O by spawning commands off the reactor thread. (#540)

### Scheduler plugin

- Fix Web UI error when saving preferences before opening the Scheduler tab.

### Stats plugin

- Add configurable legend overlay to GTK Stats graphs. (#528)

### Packaging

- Add `cryptography` dependency. (#4008)
- Change dev build versions to include the git hash, such as `2.2.1.dev65+g0522cc165`. (#4011)
- Change minimum Twisted dependency to >= 22.1.0 and zope.interface to >= 5.4. (#4018)
- Fix `deluge[all]` not installing `distro`, `pygeoip` and `windows-curses`. (#4007)
- Remove `setuptools` runtime dependency. (#4014)
- Remove `pyasn1` dependency. (#4007)
- Remove `pyOpenSSL` and `pyxdg` dependencies. (#4018)

## 2.2.0 (2025-04-28)

### Breaking changes

- Removed Python 3.6 support (Python >= 3.7)

### Core

- Fix GHSL-2024-189 - insecure HTTP for new version check.
- Fix alert handler segfault.
- Add support for creating v2 torrents.

### GTK UI

- Fix changing torrent ownership.
- Fix upper limit of upload/download in Add Torrent dialog.
- Fix #3339 - Resizing window crashes with Piecesbar or Stats plugin.
- Fix #3350 - Unable to use quick search.
- Fix #3598 - Missing AppIndicator option in Preferences.
- Set Appindicator as default for tray icon on Linux.
- Add feature to switch between dark/light themes.

### Web UI

- Fix GHSL-2024-191 - potential flag endpoint path traversal.
- Fix GHSL-2024-188 - js script dir traversal vulnerability.
- Fix GHSL-2024-190 - insecure tracker icon endpoint.
- Fix unable to stop daemon in connection manager.
- Fix responsiveness to avoid "Connection lost".
- Add support for network interface name as well as IP address.
- Add ability to change UI theme.

### Console UI

- Fix 'rm' and 'move' commands hanging when done.
- Fix #3538 - Unable to add host in connection manager.
- Disable interactive-mode on Windows.

### UI library

- Fix tracker icon display by converting to png format.
- Fix splitting trackers by newline
- Add clickable URLs for torrent comment and tracker status.

### Label

- Fix torrent deletion not removed from config.
- Fix label display name in submenu.

### AutoAdd

- Fix #3515 - Torrent file decoding errors disabled watch folder.

## 2.1.1 (2022-07-10)

### Core

- Fix missing trackers added via magnet
- Fix handling magnets with tracker tiers

## 2.1.0 (2022-06-28)

### Breaking changes

- Python 2 support removed (Python >= 3.6)
- libtorrent minimum requirement increased (>= 1.2).

### Core

- Add support for SVG tracker icons.
- Fix tracker icon error handling.
- Fix cleaning-up tracker icon temp files.
- Fix Plugin manager to handle new metadata 2.1.
- Hide passwords in config logs.
- Fix cleaning-up temp files in add_torrent_url.
- Fix KeyError in sessionproxy after torrent delete.
- Remove libtorrent deprecated functions.
- Fix file_completed_alert handling.
- Add plugin keys to get_torrents_status.
- Add support for pygeoip dependency.
- Fix crash logging to Windows protected folder.
- Add is_interface and is_interface_name to validate network interfaces.
- Fix is_url and is_infohash error with None value.
- Fix load_libintl error.
- Add support for IPv6 in host lists.
- Add systemd user services.
- Fix refresh and expire the torrent status cache.
- Fix crash when logging errors initializing gettext.

### Web UI

- Fix ETA column sorting in correct order (#3413).
- Fix defining foreground and background colors.
- Accept charset in content-type for json messages.
- Fix 'Complete Seen' and 'Completed' sorting.
- Fix encoding HTML entities for torrent attributes to prevent XSS.

### Gtk UI

- Fix download location textbox width.
- Fix obscured port number in Connection Manager.
- Increase connection manager default height.
- Fix bug with setting move completed in Options tab.
- Fix adding daemon accounts.
- Add workaround for crash on Windows with ico or gif icons.
- Hide account password length in log.
- Added a torrent menu option for magnet copy.
- Fix unable to prefetch magnet in thinclient mode.
- Use GtkSpinner when testing open port.
- Update About Dialog year.
- Fix Edit Torrents dialogs close issues.
- Fix ETA being copied to neighboring empty cells.
- Disable GTK CSD by default on Windows.

### Console UI

- Fix curses.init_pair raise ValueError on Py3.10.
- Swap j and k key's behavior to fit vim mode.
- Fix torrent details status error.
- Fix incorrect test for when a host is online.
- Add the torrent label to info command.

### AutoAdd

- Fix handling torrent decode errors.
- Fix error dialog not being shown on error.

### Blocklist

- Add frequency unit to interval label.

### Notifications

- Fix UnicodeEncodeError upon non-ascii torrent name.

## 2.0.5 (2021-12-15)

### WebUI

- Fix js minifying error resulting in WebUI blank screen.
- Silence erronous missing translations warning.

## 2.0.4 (2021-12-12)

### Packaging

- Fix python optional setup.py requirements

### Gtk UI

- Add detection of torrent URL on GTK UI focus
- Fix piecesbar crashing when enabled
- Remove num_blocks_cache_hits in stats
- Fix unhandled error with empty clipboard
- Add torrentdetails tabs position menu (#3441)
- Hide pygame community banner in console
- Fix cmp function for None types (#3309)
- Fix loading config with double-quotes in string
- Fix Status tab download speed and uploaded

### Web UI

- Handle torrent add failures
- Add menu option to copy magnet URI
- Fix md5sums in torrent files breaking file listing (#3388)
- Add country flag alt/title for accessibility

### Console UI

- Fix allowing use of windows-curses on Windows
- Fix hostlist status lookup errors
- Fix AttributeError setting config values
- Fix setting 'Skip' priority

### Core

- Add workaround libtorrent 2.0 file_progress error
- Fix allow enabling any plugin Python version
- Export torrent get_magnet_uri method
- Fix loading magnet with resume_data and no metadata (#3478)
- Fix httpdownloader reencoding torrent file downloads (#3440)
- Fix lt listen_interfaces not comma-separated (#3337)
- Fix unable to remove magnet with delete_copies enabled (#3325)
- Fix Python 3.8 compatibility
- Fix loading config with double-quotes in string
- Fix pickle loading non-ascii state error (#3298)
- Fix creation of pidfile via command option
- Fix for peer.client UnicodeDecodeError
- Fix show_file unhandled dbus error

### Documentation

- Add How-to guides about services.

### Stats plugin

- Fix constant session status key warnings
- Fix cairo error

### Notifications plugin

- Fix email KeyError with status name
- Fix unhandled TypeErrors on Python 3

### Autoadd plugin

- Fix magnet missing applied labels

### Execute plugin

- Fix failing to run on Windows (#3439)

## 2.0.3 (2019-06-12)

### Gtk UI

- Fix errors running on Wayland (#3265).
- Fix Peers Tab tooltip and context menu errors (#3266).

### Web UI

- Fix TypeError in Peers Tab setting country flag.
- Fix reverse proxy header TypeError (#3260).
- Fix request.base 'idna' codec error (#3261).
- Fix unable to change password (#3262).

### Extractor plugin

- Fix potential error starting plugin.

### Documentation

- Fix macOS install typo.
- Fix Windows install instructions.

## 2.0.2 (2019-06-08)

### Packaging

- Add systemd deluged and deluge-web service files to package tarball (#2034)

### Core

- Fix Python 2 compatibility issue with SimpleNamespace.

## 2.0.1 (2019-06-07)

### Packaging

- Fix `setup.py` build error without git installed.

## 2.0.0 (2019-06-06)

### Codebase

- Ported to Python 3

### Core

- Improved Logging
- Removed the AutoAdd feature on the core. It's now handled with the AutoAdd
  plugin, which is also shipped with Deluge, and it does a better job and
  now, it even supports multiple users perfectly.
- Authentication/Permission exceptions are now sent to clients and recreated
  there to allow acting upon them.
- Updated SSL/TLS Protocol parameters for better security.
- Make the distinction between adding to the session new unmanaged torrents
  and torrents loaded from state. This will break backwards compatibility.
- Pass a copy of an event instead of passing the event arguments to the
  event handlers. This will break backwards compatibility.
- Allow changing ownership of torrents.
- File modifications on the auth file are now detected and when they happen,
  the file is reloaded. Upon finding an old auth file with an old format, an
  upgrade to the new format is made, file saved, and reloaded.
- Authentication no longer requires a username/password. If one or both of
  these is missing, an authentication error will be sent to the client
  which should then ask the username/password to the user.
- Implemented sequential downloads.
- Provide information about a torrent's pieces states
- Add Option To Specify Outgoing Connection Interface.
- Fix potential for host_id collision when creating hostlist entries.

### Gtk UI

- Ported to GTK3 (3rd-party plugins will need updated).
- Allow changing ownership of torrents.
- Host entries in the Connection Manager UI are now editable.
- Implemented sequential downloads UI handling.
- Add optional pieces bar instead of a regular progress bar in torrent status tab.
- Make torrent opening compatible with all Unicode paths.
- Fix magnet association button on Windows.
- Add keyboard shortcuts for changing queue position:
  - Up: `Ctrl+Alt+Up`
  - Down: `Ctrl+Alt+Down`
  - Top: `Ctrl+Alt+Shift+Up`
  - Bottom: `Ctrl+Alt+Shift+Down`

### Web UI

- Server (deluge-web) now daemonizes by default, use '-d' or '--do-not-daemonize' to disable.
- Fixed the '--base' option to work for regular use, not just with reverse proxies.

### Blocklist Plugin

- Implemented whitelist support to both core and GTK UI.
- Implemented IP filter cleaning before each update. Restarting the deluge
  daemon is no longer needed.
- If "check_after_days" is 0(zero), the timer is not started anymore. It
  would keep updating one call after the other. If the value changed, the
  timer is now stopped and restarted using the new value.
