# AI Lab Autopilot: Action Catalog

The complete list of what AI Lab Autopilot can do to a lab computer. Nothing outside this list can run.
Context: [ARCHITECTURE.md](ARCHITECTURE.md#8-authentication-authorization-and-approval). Definitions are in [`packages/action-catalog`](../packages/action-catalog/src/autopilot_action_catalog/__init__.py), and the code that performs them is in [`apps/executor`](../apps/executor/src/autopilot_executor/handlers.py).

## 1. Actions

| Key | Risk | Parameters | Windows | Linux |
|---|---|---|---|---|
| `refresh_inventory` | low | – | Reads hardware size | Same |
| `flush_dns_cache` | low | – | `ipconfig /flushdns` | `resolvectl flush-caches` |
| `sync_time` | low | – | `w32tm /resync` | Restarts the installed time service, or `chronyc makestep` |
| `clear_temp_files` | medium | `min_age_days`: 7–90 | `C:\Windows\Temp` | `/tmp`, `/var/tmp` |
| `restart_service` | medium | `service_key`: `print_spooler` or `time_service` | `sc stop`, `sc start` | `systemctl restart` |
| `restart_computer` | high | `delay_seconds`: 60–3600 | `shutdown /r`, with a warning | `shutdown -r`, with a warning |

Every program is a fixed file in a system folder. It is started without a shell, its arguments come from our code, and its output is thrown away.

**`clear_temp_files`** deletes a file only if it was not created, changed or opened during the chosen period. It never follows links, never enters personal folders, and leaves empty folders in place. It stops after 10 minutes per folder.

**`restart_computer`** is refused by the computer unless its administrator allowed it when installing the executor. A policy in the web app cannot change that.

## 2. Who decides

An action runs only if all of these agree:

1. An organization administrator turned maintenance on, and turned this action on. Both are off at first.
2. The executor is installed on the computer and accepts the action.
3. A person with the right role approved exactly this action, computer and parameters.

| Risk | Approval by | Extra rule |
|---|---|---|
| low | Technician or higher | – |
| medium | Lab administrator or higher | – |
| high | Organization administrator | A different person from the requester, who confirmed their password in the last 10 minutes |

## 3. What a computer reports back

Only a code from a fixed list, and these numbers: `cpu_cores` and `memory_bytes` for `refresh_inventory`; `files_deleted`, `files_skipped` and `bytes_freed` for `clear_temp_files`. The server discards anything else.

## 4. Add or change an action

1. Write down what it does, what can go wrong and why it is needed. Ask for a security review.
2. Add it to the catalog. No parameter may be a command, script, path, program, service name, URL or free text. Offer a fixed list instead.
3. Write the handler in the executor, with tests on Windows and Linux.
4. If an existing action changes its effect or parameters, raise its version. Open requests for the old version are then cancelled instead of run.
5. Release a new executor. Until it is installed on a computer, the web app does not offer the action there.
