# Outomation: University MYCAMU Outing Portal Automation

Autonomous, production-ready Playwright browser automation that automatically creates and approves weekend outing gate passes for **Maydhaansh Nanda** on the [ University MYCAMU Parent Portal](https://student.camu.in/).

---

## Features
- **100% Autonomous & Headless**: Runs seamlessly in the background without user intervention.
- **Dynamic Date Computation**: Automatically computes the upcoming Thursday, Friday, Saturday, and Sunday in `Asia/Kolkata` time (e.g., `17-Dec-2026` through `20-Dec-2026`).
- **Idempotent Pre-Checks**:
  - If a gate pass for a day is already **Approved**, it skips it.
  - If a gate pass is **Submitted**, it proceeds directly to the **Parent Approval** step without creating a duplicate.
  - If missing, it creates a new **Week End Gate Pass** (Thursday `3:00 PM – 9:00 PM`; Friday–Sunday `9:00 AM – 9:00 PM`, Reason: *Outing*) and approves it.
- **Anti-Bot / DevTools Bypass**: Intercepts and neutralizes client-side devtools-blocking scripts (`disable-devtool`) dynamically.
- **Session Persistence**: Keeps browser sessions in `./chrome_profile` across runs, minimizing unnecessary logins while handling session expirations gracefully.
- **Single-Instance Locking**: Prevents race conditions and double triggers using `/tmp/woxsen_mycamu_gatepass.lock`.
- **Scheduled Weekly**: Runs every **Thursday at 10:00 AM IST** via macOS `launchd`.

---

## Directory Structure
```
Outomation/
├── .env                              # Credentials and configuration (git-ignored)
├── .gitignore                         # Excludes secrets, logs, profiles, locks
├── requirements.txt                   # python-dotenv, playwright
├── venv/                              # Virtual environment
├── camu_bot.py                        # Core automation script
├── com.woxsen.mycamu.gatepass.plist   # macOS launchd configuration
├── run.sh                             # Convenience wrapper script
├── chrome_profile/                    # Persistent browser session profile (git-ignored)
└── logs/                              # Execution logs & error screenshot
    ├── execution_YYYY-MM-DD.log
    ├── launchd_stdout.log
    └── launchd_stderr.log
```

---

## CLI Usage

### 1. Test Run (Dry-Run + Visible Window)
Validates selectors, tests login, scans existing records, fills forms, and cancels without saving:
```bash
./venv/bin/python camu_bot.py --dry-run --headed
```

### 2. Live Run (Headless Production Mode)
Executes real gate pass creation and parent approval in the background:
```bash
./venv/bin/python camu_bot.py
```
Or via the helper script:
```bash
./run.sh
```

### 3. Live Run with Visible Browser
```bash
./venv/bin/python camu_bot.py --headed
```

---

## macOS launchd Scheduler

The automation is registered as a background LaunchAgent scheduled to trigger every **Thursday at 10:00 AM IST**.

### Plist Location
```
~/Library/LaunchAgents/com.woxsen.mycamu.gatepass.plist
```

### Management Commands

- **Check Status**:
  ```bash
  launchctl list | grep com.woxsen.mycamu.gatepass
  ```
- **Trigger Manually Now via launchd**:
  ```bash
  launchctl start com.woxsen.mycamu.gatepass
  ```
- **Unload / Disable Schedule**:
  ```bash
  launchctl unload ~/Library/LaunchAgents/com.woxsen.mycamu.gatepass.plist
  ```
- **Reload / Enable Schedule**:
  ```bash
  launchctl load ~/Library/LaunchAgents/com.woxsen.mycamu.gatepass.plist
  ```

---

## Logs & Monitoring
All logs are written to `logs/`:
- **Execution Logs**: `logs/execution_YYYY-MM-DD.log`
- **Scheduler Outputs**: `logs/launchd_stdout.log` & `logs/launchd_stderr.log`
- **Error Screenshots**: Saved as `logs/error_YYYYMMDD_HHMMSS.png` if any step fails.

