# Installer error reports and privacy

The repository-local `tools/cortex` launcher delegates installs to the existing
ecosystem installer. Running `tools/ecosystem_install.py` directly keeps its
previous behavior. The launcher does not install a global command.

## Choose a receiver and give consent

Reporting starts **off**. There is no default receiver. A deployment must supply
a trusted HTTPS endpoint in `CX_TELEMETRY_URL`. Review the operator's retention
and deletion policy before opting in. Do not include credentials in that URL.

On the first interactive install with a receiver configured, the launcher shows
the destination and asks whether to send reports. Enter defaults to no. Scripts
never answer the question. To make or change the choice yourself, run these
commands from the repository root.

```sh
./tools/cortex config telemetry status
./tools/cortex config telemetry on
./tools/cortex install pip:wheel
./tools/cortex config telemetry off
```

Install previews are the default. Only `--apply` runs package managers.
Consent lives in `~/.config/cx/diagnostics` for this user and this exact URL.
A different URL requires its own opt-in. Turning reporting off stops future
reports. It cannot recall requests already in flight or erase past receipts.

## What leaves this machine

An invalid package specification, missing package manager, failed pip preflight
or failed install can trigger one HTTPS POST. The body uses fixed messages and
known installer frame names. For example,

```json
{
  "error": "ValueError",
  "stage": "parse",
  "message": "Invalid package specification",
  "stack": ["main", "install_command"],
  "cx_core": "0.1.0-1",
  "cpu": "x86_64",
  "linux": "6.8",
  "python": "3.12"
}
```

No exception text, command line, package name, username, path, device ID,
API key or IP address goes into the body. The receiver can see the connection's
source IP and time. Coarse system information may distinguish unusual setups.

Before each attempt the launcher appends the exact body as one line to
`~/.local/state/cx/diagnostics.jsonl`. If it cannot write that log it skips
the report. An entry records an attempt, not confirmation of delivery. The file
stays local until you delete it. There is no replay queue, redirect or retry.
Use `tail ~/.local/state/cx/diagnostics.jsonl` to inspect recent attempts.
