# Quickstart

This brings ProPulse up on one machine, from a fresh clone to the dashboard. Every `companion`
command below exists in the repository's command line; the other tools it uses (Git, Docker, uv,
LM Studio or Ollama) are named as prerequisites. Where Windows PowerShell and the macOS shell
differ, both are shown.

ProPulse is a single-user tool. It runs on your machine, reads your CV from a folder on your
machine, and has no operation that submits an application.

## Prerequisites

- **Git**, to clone the repository.
- **Docker Desktop**, running. On Windows it must use the WSL 2 backend (the default on Windows 11).
  The app and its frontend are built inside the image, so Node is not needed on the host; you only
  need Node 22 to work on the frontend outside Docker.
- **uv** ([install guide](https://docs.astral.sh/uv/getting-started/installation/)). uv provides
  the Python the companion needs (3.13); you do not install Python yourself.

  ```powershell
  # Windows PowerShell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```

  ```sh
  # macOS
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

- **A local inference runtime, running natively on the host: LM Studio (the shipped default) or
  Ollama.** It is not in a container on purpose: a container on macOS cannot use the Apple Silicon
  GPU, and the model files (several gigabytes) stay where the runtime already keeps them on the
  host. The app reaches the runtime from its container through `host.docker.internal`
  ([ADR-0006](adr/0006-local-first-inference-with-a-metered-cloud-fallback.md)). Every role in
  [`propulse/config/models.toml`](../propulse/config/models.toml) runs on `openai/gpt-oss-20b` in
  LM Studio; it needs roughly 16 GB of GPU or unified memory. A smaller machine can name another
  model in that file. The Judge alone also has a hosted fallback, which stays off until you store
  an Anthropic key (step 4).
- **An OS keychain**: Windows Credential Manager or the macOS login keychain. Both are there by
  default. The database key is created in it on the first start and never written to a file.
- **Optional, and not needed to reach the dashboard:**
  - the job-alert mailbox: a Gmail address and a Google app password for it, for the Watcher;
  - an Anthropic API key, which turns on the Judge's cloud fallback, or a hosted model's key for a
    role you route to a hosted model in `models.toml`;
  - a self-hosted Langfuse, only if you want traces of the model calls
    ([ADR-0011](adr/0011-traces-stay-on-the-users-machine.md)).
  - Microsoft Edge (Windows) or Google Chrome (macOS, Linux) installed, for the optional form
    pre-fill, which drives that browser visibly and has no submit operation
    ([ADR-0008](adr/0008-visible-browser-pre-fill-and-the-submit-boundary.md)). To use the other
    one, set `PROPULSE_BROWSER_CHANNEL` to `msedge` or `chrome` in the shell that runs
    `companion start`. Nothing is downloaded. The pre-fill opens only the application forms of
    Greenhouse, Lever, Ashby, SmartRecruiters and Workday. A form embedded on an employer's
    own careers page (a link with `?gh_jid=` or `?ashby_jid=`) and LinkedIn are refused, and
    a Workday form usually asks for an account, where the pre-fill stops: in each case,
    Copy Package gives you everything to paste.

## Steps

### 1. Clone the repository

```sh
git clone <the repository URL> ProPulse
cd ProPulse
```

### 2. Install the companion's dependencies

```sh
uv sync
```

This creates `.venv` in the clone with the app's full dependencies plus the default `dev` and
`companion` groups (the tests and linters, and the OS keychain library). The companion runs from
it; the app itself runs from its own environment, built inside the image.

### 3. Start the inference runtime and load the model

With LM Studio, [download it](https://lmstudio.ai/download), open it once, then run
`lms bootstrap` (from LM Studio's own folder, as its documentation shows) to put its `lms` command
on your PATH. Then:

```sh
lms get openai/gpt-oss-20b
lms load openai/gpt-oss-20b -c 16384 -y
lms server start
```

`-c 16384` sets the context window: the CV import sends the whole CV to the model, and a smaller
window truncates it. You can do the same in LM Studio's window instead: download the model, load
it with a 16384-token context, and start the local server on port 1234. `lms ps` lists what is
loaded; each `model` in `models.toml` must be one of those identifiers.

With Ollama instead, pull the model (`ollama pull gpt-oss:20b`), then edit every `lmstudio` row of
[`propulse/config/models.toml`](../propulse/config/models.toml) to `provider = "ollama"` and
`model = "gpt-oss:20b"`, and remove its `effort` line (Ollama rows refuse one).

If the runtime is not on its default port, copy [`.env.example`](../.env.example) to `.env` and set
`LMSTUDIO_BASE_URL` or `OLLAMA_BASE_URL`. `.env` holds non-secret settings only.

### 4. Optional: store keys in the keychain

Each key is typed at a hidden prompt, never as an argument, and stored in the OS keychain:

```sh
uv run python -m companion key set imap
uv run python -m companion key list
```

`key set imap` asks for the job-alert mailbox's Gmail address, then its app password. Skip this
step entirely to run with local models and no mailbox; you can store a key later and start again.

Two more keys change what the app does, so store them only when you mean it:

- `uv run python -m companion key set anthropic` stores an Anthropic API key. Storing it alone
  turns on the Judge's cloud fallback: when the local Judge fails, its input goes to Anthropic,
  metered against the monthly cap.
- `uv run python -m companion key set langfuse` stores the Langfuse keys. They are used only when
  `PROPULSE_TRACES_URL` is set in `.env` (see [`.env.example`](../.env.example)).

### 5. Start ProPulse

```sh
uv run python -m companion start
```

ProPulse starts through the companion, not `docker compose up`: the database key comes from the OS
keychain, which a container cannot reach, so the companion reads it on the host and hands it to the
container in the process environment
([ADR-0005](adr/0005-encryption-key-custody-lives-outside-the-container.md)).

The first start builds the image, which takes a few minutes. The companion keeps this terminal
until you stop it with Ctrl+C; run every other command in a second terminal.

### 6. Open the app

Once the app answers, the companion opens <http://127.0.0.1:8000> in your default browser, once.
To start without it, run `uv run python -m companion start --no-browser`, or set
`PROPULSE_NO_BROWSER=1` in `.env` or in the shell that runs `companion start`. If no browser can
be opened (a text-mode browser is never used), the companion prints the address: open it
yourself. If another server already answers on that address, the companion says so and opens
nothing. The app listens on loopback only, which is why it has no login.

### 7. Go through the first-run checks

The page shows **First run** and "Three checks before the first morning list." Each check is a
panel, stamped `PASSED`, `NOT PASSED` or `WAITING`, and a panel waits until the one before it
passes. A failed panel shows its remedy. The same checks print in the terminal with:

```sh
uv run python -m companion gate
```

1. **Keychain.** Passes when the companion found or created the database key. The keychain is
   checked only when ProPulse starts: once a keychain problem is fixed, stop ProPulse with Ctrl+C
   and run `uv run python -m companion start` again; **Check again** does not clear it. On macOS,
   the first start may ask whether Python may use the keychain: allow it.
2. **Local model.** Passes when the runtime answers and lists the model every role needs; after a
   fix, press **Check again**. Under it, **Roles that leave the machine** reads "none — everything
   runs locally" when no Anthropic or other hosted key is stored and no role is routed to a hosted
   model. With the Anthropic key stored, it lists the Judge's fallback.
3. **CV location.** Passes when your master CV is in the inbox of the ProPulse data directory, as
   `cv.docx` or `cv.pdf` (one of the two, not both). The companion creates the data directory on
   the first start; create the `inbox` folder in it and copy your CV there, then press **Check
   again**:

   ```powershell
   # Windows PowerShell
   New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\ProPulse\inbox"
   Copy-Item C:\path\to\your-cv.docx "$env:LOCALAPPDATA\ProPulse\inbox\cv.docx"
   ```

   ```sh
   # macOS
   mkdir -p ~/Library/Application\ Support/ProPulse/inbox
   cp ~/path/to/your-cv.docx ~/Library/Application\ Support/ProPulse/inbox/cv.docx
   ```

   The panel is then stamped `IMPORT PENDING`. Press **Import**: the local model reads the CV,
   which can take a few minutes. Check **What the import found**, then press **Confirm** (or
   **Discard** and import again).

### 8. The dashboard

Once the three checks pass and the CV is confirmed, the dashboard replaces the panels, with the line
"ProPulse is set up. The Watcher runs at 6am and 6pm."

Next, set your scoring criteria. Copy [`criteria.example.toml`](../criteria.example.toml) to
`criteria.toml` (git ignores it), edit it to taste, then pipe it in:

```powershell
# Windows PowerShell (it has no `<` redirection; the first line keeps accents intact)
Copy-Item criteria.example.toml criteria.toml
$OutputEncoding = [Text.UTF8Encoding]::new($false)
Get-Content -Raw -Encoding UTF8 criteria.toml | uv run python -m companion criteria set
```

```sh
# macOS
cp criteria.example.toml criteria.toml
uv run python -m companion criteria set < criteria.toml
```

`uv run python -m companion help` lists every other command.

## Stop and update

- **Stop:** press Ctrl+C in the terminal running `companion start`. The companion then runs
  `docker compose down`, which removes the container, and the database key leaves with it. The
  encrypted store stays in the data directory.
- **Update:** after `git pull` (and `uv sync` if dependencies changed), the next
  `uv run python -m companion start` rebuilds the image, since every start builds it; unchanged
  layers come from Docker's cache, so only what changed is rebuilt.
- **Restart the companion after an update:** the companion keeps running the code it started
  with. After an update, stop it with Ctrl+C and run `uv run python -m companion start` again, so
  the companion and the app speak the same protocol. An older companion still fills forms, but
  the app then never learns that the filled window closed, and asks whether you sent the
  application only on a later opening of the Brief.
- **Data directory:** set `PROPULSE_HOST_DATA_DIR` in the shell that runs `companion start` to keep
  the store somewhere else. The inbox paths of step 7 then follow it: `<that directory>/inbox`.

## Troubleshooting

- **The app refuses to start: "the app runs as uid 10001 and cannot write …".** A database created
  by an earlier image belongs to another user. The message prints the exact command that gives the
  store back to the app, prefixed with `MSYS_NO_PATHCONV=1`. In Git Bash, run it as printed; in
  PowerShell, drop that prefix. It has this shape, with your data directory in place of the
  placeholder:

  ```sh
  MSYS_NO_PATHCONV=1 docker run --rm -u 0 -v "<the ProPulse data directory>:/data" --entrypoint chown propulse:local 10001:10001 /data /data/propulse.db
  ```

  Then start ProPulse again.
- **Local model: NOT PASSED, LM Studio did not answer.** Start LM Studio's local server
  (`lms server start`) and check that `lms ps` lists `openai/gpt-oss-20b`, then press **Check
  again**. If the server is on another port, set `LMSTUDIO_BASE_URL` in `.env` and start ProPulse
  again.
- **The keychain prompt, or Keychain: NOT PASSED.** On macOS, answer the keychain prompt with Allow
  (or Always Allow); a denied prompt fails the check, and the app's page names the remedy. On both
  systems, remove any `PYTHON_KEYRING_BACKEND` variable or `keyringrc.cfg` override: the companion
  refuses a keyring backend that would store the key in a file. The keychain is checked only at
  start, so stop ProPulse with Ctrl+C and run `uv run python -m companion start` again after the
  fix.
- **Docker Compose could not run.** Start Docker Desktop, wait until it says it is running, then
  start ProPulse again.

## Verified on

A row is filled only after someone followed this page, command by command, on a clean machine.

| Platform | Date | ProPulse commit | By |
|---|---|---|---|
| Windows 11 |  |  |  |
| macOS 14+ (Apple Silicon) |  |  |  |
