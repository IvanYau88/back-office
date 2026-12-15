# Running Hugo always on

Hugo's runtime is two long-running commands: `hugo runtime scheduler` turns due timers into events every minute, and `hugo runtime worker` runs pending events.
Both run in WSL under systemd, as user services, and Windows Task Scheduler keeps WSL running and wakes the PC for the nightly triage.
Nothing in this folder is installed by Hugo itself: each step below is the owner's to run.

Nightly triage is always a dry run, and the mail poll only reads (LIST and EXAMINE).

## What is already in place on this PC

- `/etc/wsl.conf` already has `systemd=true`, and systemd is PID 1, so nothing there needs to change.
- Lingering is already on for the WSL user (`loginctl show-user $USER -p Linger` says `Linger=yes`), so user services run without a login session.
  If it ever says `no`, `sudo loginctl enable-linger $USER` turns it on.

## 1. Try it in the foreground first

```bash
cd ~/back-office
uv run hugo runtime scheduler   # one terminal
uv run hugo runtime worker      # another terminal
uv run hugo runtime status      # the lease, open events, timers, and the outbox
uv run hugo outbox              # what Hugo has for you
```

Stop either with Ctrl-C.
A worker stopped any way at all, even `kill -9`, loses nothing: the next worker takes the lease over and retries what it was doing, skipping work already done.

## 2. Install the systemd user services

```bash
mkdir -p ~/.config/systemd/user
cp ~/back-office/deploy/systemd/hugo-*.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now hugo-scheduler.service hugo-worker.service
systemctl --user status hugo-scheduler.service hugo-worker.service
journalctl --user -u hugo-worker.service -f   # follow the worker
```

The units expect the repository at `~/back-office` and its virtual environment at `~/back-office/.venv` (`uv sync` makes it).
To stop and remove them:

```bash
systemctl --user disable --now hugo-scheduler.service hugo-worker.service
rm ~/.config/systemd/user/hugo-scheduler.service ~/.config/systemd/user/hugo-worker.service
systemctl --user daemon-reload
```

## 3. Keep WSL running, and wake the PC for the nightly run (Windows)

WSL shuts a distro down when nothing in it is running from Windows, which would stop the services.
Two scheduled tasks fix that, and neither needs Windows admin, so a normal terminal imports both (WSL's own interop works too):

```powershell
schtasks /Create /XML "\\wsl.localhost\Ubuntu\home\<user>\back-office\deploy\windows\hugo-keep-wsl.xml" /TN "Hugo\Keep WSL running"
schtasks /Create /XML "\\wsl.localhost\Ubuntu\home\<user>\back-office\deploy\windows\hugo-nightly-wake.xml" /TN "Hugo\Nightly wake"
```

Task Scheduler reads only UTF-16 task files, so git checks these two out as UTF-16 (`.gitattributes`) and keeps them as UTF-8 text in the repository.

- "Keep WSL running" keeps a `sleep infinity` open in the Ubuntu distro while the owner is signed in.
  It checks every 5 minutes and starts WSL again if it stopped; a logon trigger would need Windows admin, and this needs none.
- "Nightly wake" wakes the PC from sleep at 02:25, five minutes before `nightly_triage` in `hugo.toml`, and holds WSL for an hour.
  Wake timers must be allowed: Control Panel, Power Options, Change plan settings, Change advanced power settings, Sleep, Allow wake timers: Enable.
  If `nightly_triage` changes, change the task's start time to match.

A PC that was off at the nightly time runs the missed triage once, when it is next on, not once per missed night.

To remove them: `schtasks /Delete /TN "Hugo\Keep WSL running" /F` and `schtasks /Delete /TN "Hugo\Nightly wake" /F`.

## The settings

`[runtime]` in `hugo.toml`:

- `time_zone`: the owner's IANA time zone. Schedules are kept in UTC and follow daylight saving time: a nightly time that a spring-forward night skips runs an hour later, and one a fall-back night repeats runs once.
- `nightly_triage`: the local time of the nightly dry-run triage, as HH:MM.
- `poll_minutes`: how often the inbox is checked for new mail.
- `lease_seconds`: how long a silent worker keeps the lease before another can take it over.
  A worker whose process is gone is taken over at once.

The owner's standing instructions can go in `data/instructions.md`.
Every run reads the file fresh and logs only its size and a hash; in Stage 6a nothing puts it in a prompt yet.
