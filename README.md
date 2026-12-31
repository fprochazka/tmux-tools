# tmux-tools

Command line helpers for tmux, shipped as one Python package that installs several commands: `tmux-here` for the session in the directory you are standing in, `tmux-there` for the sessions on the other machines on your tailnet, and `tmux-snapshot` for saving the sessions of this machine, bringing one back with its Claude Code sessions resumed, and deleting old snapshots.

## tmux-here

Attach to the tmux session that already runs in the directory you are standing in.

**Why?** One session per project and per worktree adds up fast, and `tmux ls` lists session names rather than directories, so finding the one that belongs to the directory you just changed into means matching paths by eye.

A session matches when any of its panes has a current path equal to the current directory or below it. With one match `tmux-here` attaches to it, and with several it asks:

```
$ cd ~/code/acme/shop
$ tmux-here

Sessions in /home/you/code/acme/shop:

   1) acme/shop [current]
      /home/you/code/acme/shop
   2) acme/shop/new-checkout
      /home/you/code/acme/shop/.worktrees/new-checkout

Enter number to attach, or a new session name (Ctrl+C to cancel):
```

With no match it proposes names instead:

```
$ cd ~/code/acme/shop
$ git remote get-url origin
git@gitlab.example.com:acme/shop.git
$ git branch --show-current
alice/new-checkout
$ tmux-here

No tmux session runs in /home/you/code/acme/shop.

   1) acme/shop/new-checkout
   2) acme/shop/alice/new-checkout
   3) acme/shop

Enter number or a new session name (Ctrl+C to cancel):
```

Another repository:

```
$ cd ~/code/scratchpad
$ git remote
$ tmux-here

No tmux session runs in /home/you/code/scratchpad.

   1) scratchpad

Enter number or a new session name (Ctrl+C to cancel):
```

Both prompts answer to the same two things. A number picks a line, anything else becomes the name of a new session started in the current directory, and a name some other session already holds is refused so that the prompt comes back. A directory with two sessions in it can want a third.

Inside tmux, `tmux-here` switches the client instead of attaching, and creates a new session detached before switching to it, so you never end up with a tmux nested inside a tmux. Outside tmux it replaces itself with the `tmux` process rather than running it as a child. It needs tmux on your PATH, and git only for the proposals.

## tmux-there

Attach to a tmux session on any machine on your Tailscale tailnet.

**Why?** Long-lived sessions live on a machine you are not sitting at, and reaching one means ssh to the host, `tmux ls`, read the names, `tmux attach -t <name>`, and the same again after every drop.

```
$ tmux-there

workshop (local)
   1) notes@workshop
      /home/you/notes

attic
   2) acme/shop@attic
      /home/you/code/acme/shop
   3) acme/shop/new-checkout@attic
      /home/you/code/acme/shop/.worktrees/new-checkout

Enter number or session@device to attach (Ctrl+C to cancel):
```

Every session goes by `session@device`, the session name and the host name of the machine it runs on. The numbering runs in one sequence across the devices, this machine first and the others by name, so the answer is a single number, or the `session@device` name as listed.

`tmux-there ls` prints the same listing, with the same numbers, and stops there instead of asking. Messages about the scan go to stderr, and no session anywhere prints nothing:

```
$ tmux-there ls

workshop (local)
   1) notes@workshop
      /home/you/notes

attic
   2) acme/shop@attic
      /home/you/code/acme/shop
   3) acme/shop/new-checkout@attic
      /home/you/code/acme/shop/.worktrees/new-checkout

```

`tmux-there attach <session@device>` attaches to that session without asking:

```
$ tmux-there attach acme/shop/new-checkout@attic
```

The name is split on its last `@`, so a session name may contain one. The device is the host name `ls` shows, or its MagicDNS name. Only that device is read, and the session has to be one `tmux-there ls` would print: a device the config file leaves out cannot be attached either. `attach` never creates a session. It exits with an error that says which part failed: tailscale could not be read, the device is unknown, offline or left out by the config, ssh could not reach it, or the session does not run there. The name has to match exactly, where `tmux attach -t` alone would settle for a prefix.

The devices come from `tailscale status --json`: every one that is online and is not a phone or a tablet. A device with no sessions is not listed, and one that answered without tmux or without a running tmux server gets no message. A device that could not be listed is named on stderr with the reason, one line each, and `attach` gives the same reason when it fails:

```
attic: Tailscale reports it offline. Its sessions are not listed.
cache: ssh could not connect to cache: ssh: connect to host cache port 22: Connection refused. Its sessions are not listed.
runner: ssh did not answer within 15 seconds. Its sessions are not listed.
```

Without a tailnet to read, the listing is this machine alone.

A remote pick hands the terminal to `ssh -t <host> tmux attach -t '=<name>'` and replaces `tmux-there` with it. The attach carries no `-d`, so a session another client already holds stays with it. A local pick behaves like `tmux-here`.

Tailscale SSH asks for a browser login every so often, in the middle of a scan:

```
$ tmux-there
attic: To authenticate, visit: https://login.tailscale.com/a/1f2e3d4c5b6a
```

Visit it and the same connection carries on and produces its listing. The probe waiting on you keeps no deadline, because no connect timeout is long enough for a person walking to a browser, so Ctrl+C is the way out.

Reaching the other machines takes tailscale running and logged in, ssh on your PATH, Tailscale SSH set up for the tailnet, and tmux on the other side. None of it is asked for until a machine is about to be read.

Without a config file every online device is scanned, which is how this is meant to be run. To narrow it, put a file at `$XDG_CONFIG_HOME/fprochazka-tmux-tools/config.toml`, or at `~/.config/fprochazka-tmux-tools/config.toml`:

```toml
[devices]
only = ["workshop", "attic"]
# skip = ["cache", "runner"]
```

`only` is the whole list of devices to scan and `skip` takes devices out of it; with both in the file, `only` is used and `skip` is ignored. The names are the host names `tailscale status` shows, matched exactly.

## tmux-snapshot

Save every tmux session of this machine to a file, with the Claude Code sessions running in its panes, and restore one of them later.

**Why?** A reboot or a crashed tmux server takes every session with it. Recreating dozens of windows by hand, each in the right directory and each with its Claude Code session resumed under the right id, is an afternoon gone.

```
$ tmux-snapshot store
/home/you/.local/state/fprochazka-tmux-tools/snapshots/20261207T093000Z.json
2 sessions, 14 windows, 11 Claude Code sessions.
```

`store` saves every session of the server: its windows with their index, name, size and pane layout, and for each pane its working directory and the program in its foreground. A shell waiting at its prompt is saved as an idle pane, and the pane that runs `tmux-snapshot store` itself counts as one.

A pane running Claude Code also keeps:

* the session's current id, from the Claude Code session registry rather than from the command line, because `/clear` gives a running session a new id while its command line keeps the old one;
* the session's current directory;
* the claude-code-auth-switch profile and role it was started with, when it went through a `claude-<profile>` launcher, and the `CLAUDE_CONFIG_DIR` it ran with;
* the command line of its process.

The Claude Code sessions are read with [cc-blackbox](https://pypi.org/project/cc-blackbox/). When they cannot be read, `store` says so on stderr and saves those panes as plain programs.

Each `store` writes a new file to `$XDG_STATE_HOME/fprochazka-tmux-tools/snapshots/`, or to `~/.local/state/fprochazka-tmux-tools/snapshots/`, named by the UTC time it was taken, so the newest snapshot is the last name in the directory. Older files stay until you delete them, for example with [`gc`](#deleting-old-snapshots), and a second `store` within the same second fails rather than replace the first one. `--to FILE` writes the snapshot elsewhere, replacing a file that is already there. The path goes to stdout and the counts to stderr. With no tmux server running, `store` exits with an error and writes nothing.

### Restoring a session

`restore` brings back one session of a snapshot, into the terminal you run it in:

```
$ tmux-snapshot restore

   1) notes  3 windows, 2 Claude Code sessions
   2) acme/shop  9 windows, 9 Claude Code sessions [exists]

Enter number or session name to restore (Ctrl+C to cancel): 1
Restored session 'notes' from /home/you/.local/state/fprochazka-tmux-tools/snapshots/20261207T093000Z.json: 3 windows, 4 panes, 2 Claude Code sessions resumed, 1 command typed without Enter.
```

It reads the newest snapshot, or the one `--from FILE` names. `--session NAME` (`-s`) picks the session without asking, and without a terminal to ask in it has to. `[exists]` marks a session that already runs on the tmux server, which cannot be restored.

The session gets its windows at their stored indices, with their stored layout, each pane in its stored directory. A window whose name you set keeps that name, and the others go on naming themselves after the program they run. Then each pane gets what ran in it:

* A Claude Code session started through a claude-code-auth-switch launcher is resumed through the same launcher, `claude-<profile> --agent-role <role> --resume <session-id>`, in the session's directory. Without a recorded role, `--agent-role` is left out and the launcher applies the role it recorded for that session.
* Any other Claude Code session is resumed with `claude`, its original arguments and `--resume <session-id>`, replacing the `--continue`, `--resume`, `--session-id` and `--fork-session` it was started with. A `CLAUDE_CONFIG_DIR` it ran with is set again with `env`.
* Any other program has its command line typed into the pane without Enter, so it is one keypress away and nothing starts twice by accident.
* An idle shell gets nothing.

Before anything changes, `restore` checks what would stand in the way, lists every problem it finds, and exits with 1 without touching tmux: a session with the name already runs, a Claude Code session of the snapshot runs right now (or the running sessions cannot be read to tell), a pane's directory is gone, or the `claude-<profile>` launcher or `claude` is not on PATH.

Then it attaches to the session, or inside tmux switches the client to it. When `-L NAME` points at another tmux server than the one you are in, it prints the command that attaches instead. `--no-attach` stays where you are. The summary goes to stderr before the attach, so it is there when you detach.

`-L NAME` talks to the tmux server `tmux -L NAME` would, instead of the default one, for both `store` and `restore`. That is also the way to try a restore on a scratch server first.

### Deleting old snapshots

`gc` deletes the snapshots that are older than `--max-age` and not among the newest `--min-count`. Both options are required:

```
$ tmux-snapshot gc --min-count 24 --max-age 7d
/home/you/.local/state/fprochazka-tmux-tools/snapshots/20261129T080000Z.json
/home/you/.local/state/fprochazka-tmux-tools/snapshots/20261129T090000Z.json
```

The count wins over the age: when no new snapshot was stored for a month, the newest 24 are still there. The age is a whole number followed by `d`, `h` or `m`, such as `7d`, `12h` or `90m`. It is counted from the UTC time in the file name, so copying or touching a file does not make it younger.

Only files in the snapshots directory named the way `store` names them are deleted or counted. Symlinks, folders and files with other names are left alone.

The path of each deleted snapshot goes to stdout, and `--dry-run` prints the same paths and deletes nothing. A snapshot that cannot be deleted is named on stderr, the rest are still deleted, and the exit code is 1. Having nothing to delete is a success.

`gc` asks nothing and needs no tmux, so it can run from cron next to `store`:

```
0 * * * * /home/you/.local/bin/tmux-snapshot store 2>&1 | logger -t tmux-snapshot
30 4 * * * /home/you/.local/bin/tmux-snapshot gc --min-count 24 --max-age 7d 2>&1 | logger -t tmux-snapshot
```

### Known limits

* The layout is exact at the stored window size. Attached from a terminal of another size, tmux scales it, and not always evenly.
* Pane ids and the messaging sockets of the Claude Code sessions change, so anything that stored a `%N` pane id or a socket path points nowhere afterwards.
* A pipeline is recorded by its first command only, and a pipeline whose first command already ended is recorded as an idle pane.
* For a Claude Code session started without a launcher, a prompt given on the command line is given again.
* Grouped sessions come back as independent sessions.
* A window name or a path with a raw newline in it is cut short at the newline. tmux keeps one only in a window name given to `new-session -n` or `new-window -n`, and in a directory name. Other control characters in a window name come back as their `\0NN` text.
* A command line with a newline inside an argument is typed with a line break inside its quotes, so the shell shows it as a continuation and its first line cannot be edited at the prompt.
* Typed commands are quoted for POSIX shells such as bash and zsh. fish reads a backslash inside single quotes differently, so a command line with one may come out changed there.
* The check that the `claude-<profile>` launcher or `claude` is on PATH uses the PATH of the shell you run `restore` in. A tmux server that already runs may have started with another PATH, and its panes use that one.

## Installation

You need Python 3.12+ and [uv](https://docs.astral.sh/uv/).

There is no PyPI release, so install from a clone as an editable uv tool. The commands land on your PATH, and edits in the clone take effect with no reinstall.

1. Clone the repository and enter it:

   ```bash
   git clone https://github.com/fprochazka/tmux-tools.git
   cd tmux-tools
   ```

2. Install the tools:

   ```bash
   uv tool install --editable .
   ```

3. Check it:

   ```bash
   tmux-here --help
   tmux-there --help
   tmux-snapshot --help
   ```

To upgrade, pull the clone and reinstall:

```bash
git pull
uv tool install --editable . --reinstall
```

To remove it, run `uv tool uninstall tmux-tools`.

### Shell completion

`tmux-there` completes the name after `attach`, and the typed text can match anywhere in `session@device`: `attach checkout<Tab>` finds `acme/shop/new-checkout@attic`. Print the script for your shell and put it where the shell looks for completions.

For zsh, any directory on your `fpath` works, as long as it is on `fpath` before `compinit` runs:

```bash
tmux-there completion zsh > ~/.zsh/completions/_tmux-there
```

For bash, the script needs [bash-completion](https://github.com/scop/bash-completion), which loads it from its user directory:

```bash
mkdir -p ~/.local/share/bash-completion/completions
tmux-there completion bash > ~/.local/share/bash-completion/completions/tmux-there
```

Every `tmux-there` and `tmux-there ls` keeps the names it listed in `$XDG_CACHE_HOME/fprochazka-tmux-tools/there-sessions`, or in `~/.cache/fprochazka-tmux-tools/there-sessions`. For 5 seconds after that, Tab reads the file and starts no Python. With an older file, Tab scans the tailnet first and waits for it, at most 5 seconds. A device that does not answer within that time is left out of the completion. A device that asks for a Tailscale SSH check is also left out, because nobody would see the URL. Run `tmux-there ls` once to do the check, and the device comes back in the completion.

Regenerate the script only when a new version changes it. The scan runs the installed `tmux-there`, so an upgrade needs no new script.

## Development

```bash
uv sync --dev
uv run pytest
uv run ruff check .
uv run ruff format .
uv run mypy
```

Run a command from the clone without installing it with `uv run tmux-here`.

```
src/tmux_tools/
├── __init__.py       # package version
├── entrypoint.py     # the bootstrap every command runs first, and the exec handover
├── console.py        # the stdout and stderr consoles, and the prompt
├── config.py         # the optional config file
├── cache.py          # the session names the last scan found, for the shell completion
├── tmux.py           # the tmux binary, here or behind ssh, and matching panes against a directory
├── tailnet.py        # the devices on the tailnet, and reading their sessions over ssh
├── naming.py         # session names proposed from the git remote and the branch
├── processes.py      # the program in the foreground of a pane, read from /proc
├── claude_sessions.py  # the running Claude Code sessions, and the command that resumes one
├── snapshot.py       # the snapshot file, capturing a tmux server into it, and which files are old enough to delete
├── restore.py        # building one session of a snapshot again, and the checks before it
├── commands/
│   ├── here.py       # the `tmux-here` command
│   ├── there.py      # the `tmux-there` command
│   └── snapshot.py   # the `tmux-snapshot` command
└── completions/      # the bash and zsh scripts `tmux-there completion` prints

tests/                # unit tests for naming, pane matching, device selection, the prompts, the config file and snapshots,
                      # and snapshot tests against a tmux server of their own
```

A new tool is a new module under `commands/` plus a line in `[project.scripts]`, and why a rule is the way it is lives in the docstrings.

### Private identifiers in commits

tmux-there is developed against a real tailnet, so tests and docs use placeholder names such as `attic` and `workshop`. [forbidden-patterns-git-hook](https://github.com/fprochazka/forbidden-patterns-git-hook) can refuse commits that contain the real ones.

MIT licensed.
