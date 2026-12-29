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

## 4. The private board

The board is a third, optional user service, `hugo-board.service`, serving `http://127.0.0.1:8765/`.
It needs a token in `.env` first:

```bash
cd ~/back-office
uv run hugo board token --new --show   # writes HUGO_BOARD_TOKEN to .env and prints it once
uv run hugo board serve                # try it in the foreground; Ctrl-C to stop
cp deploy/systemd/hugo-board.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now hugo-board.service
```

WSL forwards `localhost` to Windows, so a Windows browser on this PC reaches the board at `http://localhost:8765/`.

### A call with Hugo: the voice service

The call button on Ask Hugo needs a fourth, optional user service, `hugo-voice.service`, on `127.0.0.1:8766`.
It needs the speech files first, downloaded once as [`docs/voice.md`](../docs/voice.md) shows.

```bash
cd ~/back-office
uv run hugo voice say "What needs me today?" --out /tmp/hello.wav   # both engines work
cp deploy/systemd/hugo-voice.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now hugo-voice.service
```

### From your phone, over Tailscale

The board never listens on the home network.
A phone lets a page use the microphone only over HTTPS, so the phone reaches The Hub through `tailscale serve` on Windows, which gives this PC a free HTTPS certificate and forwards to the board on 127.0.0.1.
This works because `C:\Users\<you>\.wslconfig` has `networkingMode=mirrored`, so Windows reaches the board in WSL on 127.0.0.1.
Each step is the owner's to run, because it needs your Tailscale sign-in or your phone.

0. The board and the voice service must be running: section 4 above, and "A call with Hugo" (`systemctl --user status hugo-board.service hugo-voice.service`).
1. On the PC, run the Tailscale installer (`tailscale-setup-<version>-amd64.msi`, from https://tailscale.com/download/windows), accept the Windows prompt, and sign in when Tailscale opens.
2. In the Tailscale admin console, on the DNS page, turn on MagicDNS and HTTPS Certificates.
3. In `hugo.toml`, keep the board on 127.0.0.1 and let it answer to this PC's Tailscale name:

   ```toml
   [board]
   listen = "127.0.0.1"
   port = 8765
   tailscale = true
   ```

   Then restart the board: `systemctl --user restart hugo-board.service`.
4. In Windows PowerShell, run `tailscale serve --bg 8765`.
   It prints this PC's address, `https://<pc-name>.<tailnet-name>.ts.net/`, and keeps serving after a restart.
   `tailscale serve status` shows it, and `tailscale serve --https=443 off` stops it.
5. On the phone, install the Tailscale app and sign in to the same account.
6. On the phone, open that `https://` address, sign in with the board token, open Ask Hugo, and tap the phone button; allow the microphone when the browser asks.

If signing in on the phone says "cross-site request refused", the board is not seeing the `.ts.net` name: check `tailscale = true` and restart the board.

Tailscale connects the phone and the PC directly with encryption, so neither the page nor your voice passes through anyone else's server.
With `tailscale = true` the board accepts only names ending in `.ts.net`, besides 127.0.0.1, and still listens only on 127.0.0.1.
It can instead listen on this PC's Tailscale address (100.64.0.0/10) when Tailscale runs inside WSL, but a phone then gets plain `http`, which has no microphone, so use `tailscale serve` as below instead.

#### Without Windows admin: Tailscale inside WSL, as a user service

If the Windows installer is not an option, Tailscale can run inside WSL with no `sudo` and no admin prompt.
It uses userspace networking, so it adds no network device, and `tailscale serve` still gives the phone HTTPS.
This replaces step 1 and step 4 above; the other steps stay the same.

1. From https://pkgs.tailscale.com/stable/#static, download the latest `tailscale_<version>_amd64.tgz` and its `.sha256` file, and check them: `echo "$(cat tailscale_<version>_amd64.tgz.sha256)  tailscale_<version>_amd64.tgz" | sha256sum -c -`.
2. Unpack it and copy the two programs into your home folder:

   ```bash
   tar xzf tailscale_<version>_amd64.tgz
   mkdir -p ~/.local/opt/tailscale ~/.local/state/tailscale
   install -m755 tailscale_<version>_amd64/tailscale tailscale_<version>_amd64/tailscaled ~/.local/opt/tailscale/
   chmod 700 ~/.local/state/tailscale
   ```

3. Save this as `~/.config/systemd/user/tailscaled.service`:

   ```ini
   [Unit]
   Description=Tailscale node agent (userspace networking)
   After=network-online.target

   [Service]
   ExecStart=%h/.local/opt/tailscale/tailscaled --tun=userspace-networking --state=%h/.local/state/tailscale/tailscaled.state --socket=%h/.local/state/tailscale/tailscaled.sock --statedir=%h/.local/state/tailscale
   Restart=on-failure
   RestartSec=5

   [Install]
   WantedBy=default.target
   ```

   Then `systemctl --user daemon-reload` and `systemctl --user enable --now tailscaled.service`.
   It keeps running after you sign out because lingering is on (see the top of this file).
4. Sign this PC in: `~/.local/opt/tailscale/tailscale --socket=$HOME/.local/state/tailscale/tailscaled.sock up --hostname=<pc-name>`, and open the link it prints.
5. Serve the board to your tailnet only: `~/.local/opt/tailscale/tailscale --socket=$HOME/.local/state/tailscale/tailscaled.sock serve --bg 8765`.
   It prints the `https://<pc-name>.<tailnet-name>.ts.net/` address; `serve status` shows it, and `serve --https=443 off` stops it.
   Never use `funnel`, which would put the board on the public internet.

Because of userspace networking, programs on this PC cannot open the `.ts.net` address directly; check it from the phone, or with `tailscale nc <pc-name>.<tailnet-name>.ts.net 443`.

## The settings

`[runtime]` in `hugo.toml`:

- `time_zone`: the owner's IANA time zone. Schedules are kept in UTC and follow daylight saving time: a nightly time that a spring-forward night skips runs an hour later, and one a fall-back night repeats runs once.
- `nightly_triage`: the local time of the nightly dry-run triage, as HH:MM.
- `poll_minutes`: how often the inbox is checked for new mail.
- `lease_seconds`: how long a silent worker keeps the lease before another can take it over.
  A worker whose process is gone is taken over at once.

The owner's standing instructions can go in `data/instructions.md`.
Every run reads the file fresh and logs only its size and a hash; in Stage 6a nothing puts it in a prompt yet.
