# Agent-Driven Setup Prompts (Zero Manual Hassle)

Instead of manually creating virtualenvs, editing JSON configs, or base64-encoding `rclone.conf`, **let your AI Agent do 95% of the setup**. You only step in for the two unavoidable auth steps:

1. Entering your `FREESTYLE_API_KEY` in a **masked local terminal prompt** (never pasted into chat or committed to Git).
2. Clicking **Allow** in your browser for Google Drive OAuth (only if you choose Option B).

Pick the option that matches your goal and paste the prompt directly into **OpenCode, Claude Code, Cursor, Windsurf, Cline**, or any MCP-capable coding agent.

---

## Option A — Quick Install (Sandbox Only)

Use this if you want on-demand isolated Ubuntu + Docker VMs right away (no Google Drive upload needed yet).

```text
Please install and configure the `freestyle-mcp-sandbox` MCP server from:
https://github.com/h382110229/freestyle-mcp-sandbox

Follow these rules strictly (NEVER print, echo, or write plaintext secrets into chat, logs, or config files):

1. Check my OS, Python version (requires >= 3.11), git, and HTTPS reachability to `github.com` and `https://api.freestyle.sh`.
2. Create an isolated virtual environment at `~/.freestyle-sandbox-mcp/.venv` and install the package:
   pip install "git+https://github.com/h382110229/freestyle-mcp-sandbox.git"
3. Register `freestyle-sandbox-mcp` (absolute path to the venv binary) as an MCP server using `["--transport", "stdio"]` in your native MCP config format:
   - Reference `FREESTYLE_API_KEY` via environment variable expansion (e.g. `{env:FREESTYLE_API_KEY}` in OpenCode or `${FREESTYLE_API_KEY}` in standard `mcpServers`), NEVER inline the secret.
   - Verify the server connects and list all 12 `sandbox_*` tools.
4. Check whether `FREESTYLE_API_KEY` is already set in my environment (check `.Length` / non-empty ONLY — never print its value):
   - If NOT set, pause and give me a single masked terminal command for my OS to save `FREESTYLE_API_KEY` into my user environment (on Windows PowerShell, use `Read-Host -AsSecureString` + `[Environment]::SetEnvironmentVariable("FREESTYLE_API_KEY", ..., "User")`, NOT `setx`), and tell me whether I need to fully restart you for the new env var to load.
5. Once `FREESTYLE_API_KEY` is loaded, run a read-only smoke test by calling `sandbox_vm_list()` and report `totalCount` and `runningCount`. Do NOT create any VM yet.
```

---

## Option B — Full Install (Sandbox + VM-Direct Google Drive Uploads via `rclone`)

Use this if you want Freestyle VMs to upload build artifacts directly to a locked Google Drive folder (`rclone copy --drive-root-folder-id <ID>`, never `sync`/`delete`) without relaying large files through your local machine.

> Before pasting, replace `<YOUR_GDRIVE_FOLDER_ID>` with the folder ID from your Google Drive URL (`https://drive.google.com/drive/folders/<YOUR_GDRIVE_FOLDER_ID>`).

```text
Please install and configure `freestyle-mcp-sandbox` (with VM-direct Google Drive uploads enabled) from:
https://github.com/h382110229/freestyle-mcp-sandbox

Target Google Drive Folder ID: <YOUR_GDRIVE_FOLDER_ID>

Follow these rules strictly (NEVER print, echo, or write plaintext API keys, OAuth tokens, or `rclone.conf` contents into chat, logs, or config files):

### Phase 1: Install & Register MCP
1. Check my OS, Python version (>= 3.11), git, and HTTPS reachability to `github.com` and `https://api.freestyle.sh`.
2. Create an isolated virtual environment at `~/.freestyle-sandbox-mcp/.venv` and install:
   pip install "git+https://github.com/h382110229/freestyle-mcp-sandbox.git"
3. Register `freestyle-sandbox-mcp` (`["--transport", "stdio"]`) in your native MCP config with:
   - `FREESTYLE_API_KEY`: env-var reference (e.g. `{env:FREESTYLE_API_KEY}`)
   - `RCLONE_CONF_BASE64`: env-var reference (e.g. `{env:RCLONE_CONF_BASE64}`)
   - `RCLONE_REMOTE`: `"gdrive"`
   - `RCLONE_BASE_PATH`: `"freestyle-sandbox"`
   - `RCLONE_ROOT_FOLDER_ID`: `"<YOUR_GDRIVE_FOLDER_ID>"`
4. Verify the MCP server connects and exposes all 12 `sandbox_*` tools.

### Phase 2: Automate `rclone` & Secrets (Only Pause for Human Auth)
5. Check if `rclone` is installed (`rclone version`). If missing, install it for my OS (`brew install rclone` on macOS, `winget install Rclone.Rclone` on Windows, or official install script on Linux).
6. Run `rclone listremotes`:
   - If a `gdrive:` remote already exists, skip OAuth setup!
   - Otherwise, pause and guide me to run `rclone config` in my terminal with these exact choices:
     `n` -> name `gdrive` -> storage `drive` -> leave `client_id`/`client_secret` blank -> scope `1` (`drive`, full access so pre-existing target folders work; do NOT pick `drive.file`) -> web browser auto-auth `y` -> Shared Drive `n` -> save `y` -> quit `q`.
7. Once `gdrive:` exists, automatically read the config path from `rclone config file`, encode it as single-line Base64, and save it to my user environment variable `RCLONE_CONF_BASE64` **without ever printing the Base64 string** (print only its character length):
   - On Windows PowerShell: MUST use `[Environment]::SetEnvironmentVariable("RCLONE_CONF_BASE64", $b64, "User")` (NEVER `setx`, which silently truncates above 1024 characters).
   - On macOS/Linux: append `export RCLONE_CONF_BASE64=...` to `~/.zshrc` or `~/.bashrc` with `chmod 600`, or guide me to store it in my secret manager.
8. Check whether `FREESTYLE_API_KEY` is already set (length check only). If missing, give me a single masked terminal command for my OS to save `FREESTYLE_API_KEY` to my user environment.
9. Tell me clearly how to fully restart you (including killing any background daemon process such as `opencode-cli` on Windows) so the updated user environment variables take effect.
```

---

## Option C — End-to-End Smoke Test (With Guaranteed Zero Leftover VMs)

Paste this after restarting your Agent with credentials loaded to verify the entire pipeline end-to-end:

```text
My `FREESTYLE_API_KEY` (and `RCLONE_CONF_BASE64` if configured) are now loaded.
Please run an end-to-end smoke test using the `freestyle-sandbox` MCP tools (NEVER print or echo any secrets):

1. Call `sandbox_vm_list()` and confirm API authentication succeeds (`totalCount` and `runningCount`).
2. Call `sandbox_run` with:
   - `cmd`: `"mkdir -p out && printf 'freestyle-mcp-sandbox smoke test\\n' > out/proof.txt && date -u >> out/proof.txt && uname -a >> out/proof.txt && ls -la out"`
   - `agent`: `"smoke-test"`
   - `task_id`: `"verify-01"`
   - `on_exit`: `"pause"`
   Record `vm_id` and `workdir`.
3. (Optional — only if `RCLONE_CONF_BASE64` and `RCLONE_ROOT_FOLDER_ID` are configured):
   - Call `sandbox_vm_start(vm_id=<vm_id>, wait=True)`.
   - Call `sandbox_artifacts_rclone_copy(vm_id=<vm_id>, source_dir="/workspace/smoke-test/verify-01/out", agent="smoke-test", task_id="verify-01", dry_run=True)`.
   - Call `sandbox_artifacts_rclone_copy(vm_id=<vm_id>, source_dir="/workspace/smoke-test/verify-01/out", agent="smoke-test", task_id="verify-01", dry_run=False)`.
   - Report `status_code`, `rclone_installed_now`, `config_cleaned`, and `destination`.
4. **Mandatory cleanup (run even if any step above fails!)**:
   - Call `sandbox_vm_delete(vm_id=<vm_id>)`.
   - Call `sandbox_vm_list()` and confirm `totalCount == 0` (zero leftover VMs).
```

---

## Option D — Upgrade to the Latest Version

```text
Please upgrade my `freestyle-mcp-sandbox` installation in `~/.freestyle-sandbox-mcp/.venv` to the latest release:
1. Run `pip install --upgrade --force-reinstall --no-deps "git+https://github.com/h382110229/freestyle-mcp-sandbox.git"` (or reinstall with deps if needed).
2. Verify the installed version (`freestyle-sandbox --version` / `pip show freestyle-mcp-sandbox`) and confirm the `freestyle-sandbox` MCP server still connects with all 12 `sandbox_*` tools.
3. Do NOT touch my credentials or create any VM.
```

---

## Appendix: Safe Local Secret Snippets (No Echo, No `setx` Truncation)

### Windows (PowerShell — Normal, Non-Admin Window)

```powershell
# 1. Save FREESTYLE_API_KEY (masked input, never echoed, no 1024-char setx limit)
$apiKey = Read-Host -Prompt "Paste FREESTYLE_API_KEY (hidden)" -AsSecureString
$plainKey = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($apiKey))
[Environment]::SetEnvironmentVariable("FREESTYLE_API_KEY", $plainKey.Trim(), "User")
Remove-Variable apiKey, plainKey

# 2. Optional: Encode existing rclone.conf into RCLONE_CONF_BASE64 (prints length only)
$rclonePath = (rclone config file | Select-Object -Last 1).Trim()
$b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($rclonePath))
[Environment]::SetEnvironmentVariable("RCLONE_CONF_BASE64", $b64, "User")
Write-Host "Saved RCLONE_CONF_BASE64 (length=$($b64.Length) chars)"
Remove-Variable b64

# 3. Verify in a NEW PowerShell window (prints lengths only, never values)
"FREESTYLE_API_KEY=$($env:FREESTYLE_API_KEY.Length) chars, RCLONE_CONF_BASE64=$($env:RCLONE_CONF_BASE64.Length) chars"
```

> **OpenCode on Windows note:** After updating User environment variables, fully close OpenCode and kill any lingering background `opencode-cli` daemon before reopening:
> ```powershell
> Get-Process *opencode* -ErrorAction SilentlyContinue | Stop-Process -Force
> ```

### macOS / Linux (bash / zsh)

```bash
# 1. Masked input for FREESTYLE_API_KEY (never saved to shell history)
read -rs -p "Paste FREESTYLE_API_KEY (hidden): " FREESTYLE_API_KEY && echo
export FREESTYLE_API_KEY

# 2. Optional: Encode rclone.conf to single-line Base64
# Linux:
export RCLONE_CONF_BASE64="$(base64 -w 0 < ~/.config/rclone/rclone.conf)"
# macOS:
# export RCLONE_CONF_BASE64="$(base64 -i ~/.config/rclone/rclone.conf | tr -d '\n')"

# 3. Verify lengths only (never print values)
echo "FREESTYLE_API_KEY=${#FREESTYLE_API_KEY} chars, RCLONE_CONF_BASE64=${#RCLONE_CONF_BASE64} chars"
```
