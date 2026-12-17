# herdr-sessions

Save and restore the Claude Code sessions running in Herdr workspaces, so a reboot or a Herdr update does not lose the layout.

`snapshot` records every workspace, tab and pane together with the Claude Code session running in it. `restore` recreates whatever is missing and resumes each session with `claude --resume`.

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/eng1n88r/herdr-sessions/master/install.sh | bash
```

Or from a checkout:

```sh
make install
```

Either way the install is idempotent and does three things:

1. Puts the latest release in `~/.local/share/herdr-sessions` (a checkout is used in place).
2. Symlinks the script to `~/.local/bin/herdr-sessions` (override with `PREFIX=`).
3. Schedules `herdr-sessions snapshot --quiet` every 10 minutes: a LaunchAgent on macOS, a systemd user timer on Linux.

Needs `python3`, `curl`, `herdr` on the PATH (or in `~/.local/bin`, `/usr/bin`, `/usr/local/bin`, `/opt/homebrew/bin`; override with `HERDR=/path/to/herdr`), and `claude` on the PATH of the Herdr panes.

`make uninstall` removes the script and the schedule; `make check` runs the lint checks.

## Update

```sh
herdr-sessions update
```

Compares the running version against the latest GitHub release and, if newer, re-runs the installer for it (`herdr-sessions --version` to check). Re-running the install one-liner works too.

## Use

```sh
herdr-sessions snapshot            # save the live layout now
herdr-sessions show                # print the saved manifest (model, size, last prompt)
herdr-sessions show --json         # print the raw manifest JSON
herdr-sessions restore --dry-run   # preview what restore would do
herdr-sessions restore             # recreate workspaces/tabs/panes and resume every session
```

After a reboot: open Herdr, then run `herdr-sessions restore`. Panes that already run Claude are skipped, so it is safe to rerun.

The scheduled snapshot cannot wipe what you are about to restore: while no Claude session is running, a manifest that still holds sessions is left alone (`snapshot --force` overrides). Whenever a snapshot does drop saved sessions, the manifest it replaces is kept as `claude-sessions.prev.json`; `show --previous` and `restore --previous` read it.

## Files

| Path | What |
| --- | --- |
| `~/.config/herdr/claude-sessions.json` | saved manifest (per machine) |
| `~/.config/herdr/claude-sessions.prev.json` | the manifest from before sessions last dropped out |
| `~/.config/herdr/claude-sessions.log` | stderr of the scheduled snapshot on macOS |
| `~/.claude/sessions/<pid>.json` | Claude Code's registry of live sessions, read to map panes to session ids |

On Linux, check the timer with `systemctl --user status herdr-sessions.timer` and its output with `journalctl --user -u herdr-sessions`.

## Release

Bump `VERSION` in `herdr-sessions`, commit, then tag and push:

```sh
git tag v0.1.2 && git push origin master v0.1.2
```

The `release` workflow checks that the tag matches `VERSION`, builds `herdr-sessions.tar.gz` with its sha256, and publishes the GitHub release that the installer and `herdr-sessions update` download.

## License

MIT
