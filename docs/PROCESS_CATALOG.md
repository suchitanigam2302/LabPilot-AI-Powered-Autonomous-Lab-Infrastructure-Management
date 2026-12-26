# AI Lab Autopilot: System Process Catalog

The complete list of processes that can be monitored, and why. The code is in [`packages/process-catalog`](../packages/process-catalog/src/autopilot_process_catalog/__init__.py). This settles decision S8 on 2026-12-26.

Process monitoring is **off by default**. An organization administrator chooses entries from this list and cannot add others.

## 1. Selected processes

| Key | Windows service | Linux process | Reported | Why it is needed |
|---|---|---|---|---|
| `antimalware_engine` | `WinDefend` | `clamd` | State, CPU, memory | Scans often cause slowness, and a stopped engine leaves a computer exposed |
| `os_update` | `TrustedInstaller` | `unattended-upgr`, `packagekitd` | State | Explains temporary slowness and restarts |
| `print_spooler` | `Spooler` | `cupsd` | State | A stopped print service is a common lab fault |
| `time_service` | `W32Time` | `systemd-timesyn`, `chronyd`, `ntpd` | State | A wrong clock breaks sign-in and certificates |

The state is `running`, `stopped`, `disabled` or `not_installed`. If the agent cannot tell, it reports nothing.

## 2. How they were chosen

An entry must pass every test:

1. It belongs to the operating system or its protection, and runs under a system account.
2. A student does not start it, and its presence says nothing about a student.
3. Knowing its state helps to solve a common lab problem.
4. An agent without administrator rights can read it.

Usage is reported only where the load itself is the problem. For the others, state is enough.

**Left out**

| Candidate | Reason |
|---|---|
| Search indexer (in the first draft) | Its load rises as someone creates and edits files, so it hints at student activity. Linux has no system-wide equivalent |
| Remote desktop, login and session processes | Show when people sign in |
| Browsers, office tools, games, chat, developer tools, script interpreters | Personal use; permanently excluded |
| Other antivirus products | Could be added one at a time, after review |

## 3. How they are read

- **Windows:** the agent asks the service manager about the selected services only. It never lists processes. The service manager vouches for the service, so a program that copies its name is not counted.
- **Linux:** the agent looks for the selected names among accounts with an ID below 1000. Students' accounts start at 1000. The list of other processes is never stored or sent.
- The report has a catalog key. It has no process name, path, process ID, owner or command line.
- The server filters again. It drops keys that the college did not select and usage that this catalog does not allow.

Tested as an ordinary user on Windows 11 and Ubuntu 24.04: all four entries were readable without extra rights.

## 4. Limits to know about

- Antivirus load can rise when files are opened, so it is a weak sign that the computer is in use. Overall CPU use shows the same.
- On Windows only Microsoft Defender is recognized. With another product installed, Defender is normally stopped, and the finding says so.
- On Linux the print service exits when idle, so "stopped" is not treated as a fault there.

## 5. Changing the list

A change needs a documented lab problem, a privacy review against section 2, an update to this page and its test, and a new agent release.
