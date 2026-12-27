# Windows trial: one spare computer

Checks the monitoring agent on a real Windows computer before a better installer is built (review [C10](PRODUCTION_REVIEW.md)). Plan about three hours, most of it waiting.

> **Not tried yet.** These steps were written from the code. The connection in part 2 and the Windows installer have never been run. If a step fails, that is a result: write it down and stop there.

**Mark each step:** `[x]` passed, `[!]` failed, `[-]` skipped. Put details in [Results](#results).

## Rules

- Use a spare computer with **no student data**, and tell everyone who might use it.
- Install only the monitoring agent (`dist/agent`). Do not install the maintenance program (`dist/executor`).
- Leave antivirus on. If it blocks something, note the message. Do not add an exception.
- Never photograph or share the enrollment token or the files in `C:\ProgramData\AILabAutopilot`.
- Finish with part 7, even if the trial fails.

In this guide, **server PC** is the computer that runs LabPilot, and **trial computer** is the spare one. The example addresses are `192.168.1.10` (server PC) and `192.168.1.20` (trial computer). Replace them everywhere.

## 1. Prepare

- [ ] The trial computer has 64-bit Windows 10 or 11 on an Intel or AMD processor, internet access, and an administrator account.
- [ ] Both computers are on the same private network. Guest and college Wi-Fi often stop computers from reaching each other; a home router usually works.
- [ ] The server PC stays on and awake throughout. Its address must not change.
- [ ] You know both addresses. Run `ipconfig` on each and read "IPv4 Address".
- [ ] On the trial computer, install Python from the [Python 3.12.10 page](https://www.python.org/downloads/release/python-31210/) ("Windows installer (64-bit)"). Choose **Customize installation**, then **Install Python 3.12 for all users**.
- [ ] This prints 3.12.4 or later on the trial computer:

  ```powershell
  & "$env:ProgramFiles\Python312\python.exe" --version
  ```

- [ ] On the server PC, in Git Bash in the project folder, build the package and start LabPilot:

  ```sh
  sh apps/agent/packaging/build.sh
  docker compose up -d --build --wait
  ```

- [ ] Copy the folder `dist/agent` to `C:\LabPilotTrial\agent` on the trial computer, for example with a USB drive.

## 2. Connect the two computers

LabPilot normally answers only on the server PC, and the agent accepts only HTTPS. This part adds a small temporary gateway (Caddy). It passes on only the agent's own addresses, so the web app is not reachable from the network.

> **Decide this first.** Until part 7, devices on your network may be able to reach the agent part of a development server. Do this only on a network you trust, and only if you are allowed to change its computers. **If you already have a LabPilot server with a normal HTTPS certificate, use its address and skip this part.**

**On the server PC**, in PowerShell as an administrator:

- [ ] Set the two addresses. If you open a new window later, set them again.

  ```powershell
  $server = '192.168.1.10'
  $trial = '192.168.1.20'
  ```

- [ ] Write the gateway's settings:

  ```powershell
  New-Item -ItemType Directory -Force C:\LabPilotTrial | Out-Null
  @(
      '{',
      '    admin off',
      '    skip_install_trust',
      "    default_sni $server",
      '}',
      "https://${server}:8443 {",
      '    tls internal',
      '    handle /agent/v1/* {',
      '        reverse_proxy api:8000',
      '    }',
      '    handle {',
      '        respond 404',
      '    }',
      '}'
  ) | Set-Content -Encoding ascii C:\LabPilotTrial\Caddyfile
  ```

- [ ] Start it:

  ```powershell
  docker run -d --name labpilot-trial --network ai-lab-autopilot_app -p "${server}:8443:8443" -v C:\LabPilotTrial\Caddyfile:/etc/caddy/Caddyfile:ro caddy:2-alpine
  ```

- [ ] Allow the trial computer through the firewall:

  ```powershell
  New-NetFirewallRule -DisplayName 'LabPilot trial' -Direction Inbound -Protocol TCP -LocalPort 8443 -RemoteAddress $trial -Action Allow
  ```

  Docker may have wider firewall rules of its own, so do not rely on this rule to keep other devices out.

- [ ] Copy the gateway's certificate and show its fingerprint:

  ```powershell
  docker cp labpilot-trial:/data/caddy/pki/authorities/local/root.crt C:\LabPilotTrial\root.crt
  (Get-FileHash C:\LabPilotTrial\root.crt).Hash
  ```

- [ ] Copy `root.crt` to `C:\LabPilotTrial` on the trial computer. Copy no other file from the gateway.

**On the trial computer**, in PowerShell as an administrator:

- [ ] `(Get-FileHash C:\LabPilotTrial\root.crt).Hash` shows the same value as on the server PC.
- [ ] Trust the certificate. This computer then trusts anything the gateway signs, so it must be removed in part 7. Note the thumbprint that is printed.

  ```powershell
  Import-Certificate -FilePath C:\LabPilotTrial\root.crt -CertStoreLocation Cert:\LocalMachine\Root
  ```

- [ ] Test both addresses. Each should end with an HTTP error, **not** a connection or certificate error. The second must be 404.

  ```powershell
  Invoke-WebRequest -UseBasicParsing https://192.168.1.10:8443/agent/v1/heartbeat
  Invoke-WebRequest -UseBasicParsing https://192.168.1.10:8443/healthz
  ```

| Problem | Check |
|---|---|
| The connection times out | Addresses, firewall rule, and whether the network separates its devices |
| Certificate error | The certificate is in `Cert:\LocalMachine\Root`, and the clock is right |
| 502 | `docker compose ps` shows `api` as healthy |
| Anything else | `docker logs labpilot-trial` |

## 3. Install

**In the web app** on the server PC (http://localhost:5173):

- [ ] Create a separate organization and a lab named "Trial". Give the lab opening hours that cover the whole trial. Without them there are no offline alerts.
- [ ] Open **Computers** and create an enrollment token for 1 computer, valid for 1 hour. Leave "Also accept reinstalled computers" off.

**On the trial computer**, in PowerShell as an administrator:

- [ ] Run the installer. `Bypass` applies only to this one command.

  ```powershell
  powershell -ExecutionPolicy Bypass -File C:\LabPilotTrial\agent\install.ps1 -Server https://192.168.1.10:8443
  ```

- [ ] Paste the token when asked. Nothing appears while you paste. If pasting fails, try a right-click.
- [ ] It ends with "The agent is running". Note how long it took and any antivirus or SmartScreen message.
- [ ] The task is running, and its account is `LOCAL SERVICE`:

  ```powershell
  Get-ScheduledTask 'AI Lab Autopilot agent' | Select-Object State, @{n='Account';e={$_.Principal.UserId}}
  ```

- [ ] The log shows "agent … started" and no repeated warnings:

  ```powershell
  Get-Content C:\ProgramData\AILabAutopilot\agent.log -Tail 20
  ```

- [ ] A normal, non-administrator account cannot open `C:\ProgramData\AILabAutopilot`.

## 4. Check the readings

- [ ] The computer appears in the web app, with readings after about two minutes.
- [ ] Processor, memory and drive use roughly match Task Manager.
- [ ] This prints what could be sent. It contains the computer's name, but no user names, open programs, files or websites:

  ```powershell
  & "$env:ProgramFiles\AILabAutopilot\Scripts\autopilot-agent.exe" show
  ```

- [ ] After 30 minutes, note the agent's processor and memory use from Task Manager. Look for `autopilot-agent.exe` and its `python.exe`.

## 5. Shutdown and start

This is the most important part. The agent should tell the server when Windows shuts down, so that the computer shows **Switched off** and not **Offline**.

Windows has two kinds of shutdown. With **Fast Startup**, the Start menu's "Shut down" saves the system part of Windows and brings it back later, so the agent may get no message at all. "Offline" is a likely and useful result there.

For each row: wait until the computer is reporting, do the action, and check the web app after 1 minute and again after 15. Then turn it on, **do not sign in**, and see whether readings return within about 5 minutes.

| | Action | Hoped for | State after 1 min | After 15 min | Alert? | Readings return without sign-in? |
|---|---|---|---|---|---|---|
| [ ] | Full shutdown: `shutdown /s /t 0` | Switched off, no alert | | | | |
| [ ] | Start menu, **Shut down** | Switched off, no alert | | | | |
| [ ] | Start menu, **Restart** | Reports again by itself | | | | |
| [ ] | Sleep for 15 minutes | Offline, with an alert | | | | |

- [ ] Note whether Fast Startup is on (1) or off (0). An error means that the value is not set:

  ```powershell
  (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power').HiberbootEnabled
  ```

- [ ] After each start, look at the end of the log from before it:

| Log before the shutdown | Meaning |
|---|---|
| "agent stopped" only | The server was told |
| "the server was not told about the stop", then "agent stopped" | The agent noticed the shutdown, but the network was already gone |
| Neither | Windows did not tell the agent, or ended it too early |

## 6. Faults

- [ ] **Network loss:** disconnect the network for 15 minutes. The computer becomes **Offline** and an alert opens. Reconnect: within about 10 minutes the missing readings appear in the chart and the alert closes.
- [ ] **Monitoring off:** in **Settings**, turn monitoring off and give a reason. New readings stop. Turn it on again after 10 minutes: readings return, and the pause stays empty.
- [ ] **Reinstallation:** do the "Remove the agent" steps of part 7, but do **not** retire the computer. Wait 6 minutes. Create a token **with** "Also accept reinstalled computers" and install again. The computer keeps its old record and history, and no second one appears.

## 7. Clean up

**Remove the agent.** There is no uninstaller yet. On the trial computer, in PowerShell as an administrator:

- [ ] Save a copy of `agent.log` first if something failed.
- [ ] Stop and remove the task:

  ```powershell
  Stop-ScheduledTask 'AI Lab Autopilot agent'
  Unregister-ScheduledTask 'AI Lab Autopilot agent' -Confirm:$false
  ```

- [ ] Delete exactly these two folders. If a file is in use, restart and try again.

  ```powershell
  Remove-Item -Recurse -Force "$env:ProgramFiles\AILabAutopilot"
  Remove-Item -Recurse -Force "$env:ProgramData\AILabAutopilot"
  ```

**Remove the connection.** Skip this if you skipped part 2.

- [ ] On the trial computer, remove the certificate, using the thumbprint from part 2:

  ```powershell
  Remove-Item Cert:\LocalMachine\Root\PASTE_THUMBPRINT_HERE
  ```

- [ ] On the server PC, in PowerShell as an administrator, remove the gateway together with its private keys, and the firewall rule:

  ```powershell
  docker rm -f -v labpilot-trial
  Remove-NetFirewallRule -DisplayName 'LabPilot trial'
  ```

**Finish.**

- [ ] In the web app, open the computer and choose **Retire computer**. Revoke any unused token.
- [ ] Delete `C:\LabPilotTrial` on both computers. Uninstall Python from the trial computer if nothing else needs it.

## Results

| Question | Answer |
|---|---|
| Date, Windows edition and version (`winver`) | |
| Computer model, Wi-Fi or cable | |
| Antivirus and its messages | |
| Time to install | |
| Agent's processor and memory use after 30 minutes | |
| Fast Startup on or off | |
| Full shutdown shown as "Switched off"? | |
| Start menu shutdown shown as "Switched off"? | |
| Readings return without sign-in after each start? | |
| Reinstalled computer kept its record? | |
| Failed steps, with the exact message | |

**The trial passes** if installation works with antivirus on, readings return without sign-in after every start, a full shutdown shows "Switched off", the reinstalled computer keeps its record, and everything can be removed. A failure in the Fast Startup row does not stop the trial, but it must be solved or documented before a real lab.
