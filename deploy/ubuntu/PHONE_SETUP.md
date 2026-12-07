# Phone kill + daily digest: setup runbook (ntfy on Ubuntu, Android Pixel)

Do this once. When you finish:
- your Pixel has a **KILL** button on the home screen that stops trading;
- a `/status` button tells you whether the kill switch is armed;
- one digest arrives each morning;
- (W8, optional, C4) every paper trade and trader mode change arrives on its own topic, `ta-trades`.

The phone can never *clear* the switch: clearing is always done on the server, by you.

Design and reasoning: `specs/09_w5_operator_ops.md`. Short version for the server: `README.md` in this folder,
section "Phone kill + daily digest".

Where each kind of fact comes from:
- **ntfy commands** come from docs.ntfy.sh, read 2026-12-07.
- **Tailscale commands** come from tailscale.com/kb.
- **Android menu names** are from memory and may differ slightly on your Pixel's Android version. Steps marked
  **(check)** are ones nobody has run against this setup yet: confirm each as you go.

```
Pixel (main phone, always on)            Ubuntu server
  Tailscale app  ── tailnet-only HTTPS ──▶  tailscale serve :443 ──▶ ntfy 127.0.0.1:8090
  HTTP Shortcuts: KILL / STATUS  ─POST▶ ta-cmd ──▶ ta-killbot ──▶ touch KILL_SWITCH ──▶ trader HALTs
  ntfy app  ◀── ta-ops ◀── confirmations, /status replies, daily digest (ta-digest)
  ntfy app  ◀── ta-trades ◀── every paper fill + mode change (ta-tradebot, reads the journal read-only)
```

---

## Part A — ntfy server (Ubuntu)

### A1. Install from the official apt repository

Check your architecture first. Use `arm64` in the repo line below if this prints `arm64`:

    dpkg --print-architecture

Then:

    sudo mkdir -p /etc/apt/keyrings
    sudo curl -L -o /etc/apt/keyrings/ntfy.gpg https://archive.ntfy.sh/apt/keyring.gpg
    gpg --show-keys /etc/apt/keyrings/ntfy.gpg

**Stop unless the fingerprint is exactly** `55BA 774A 6F5E E674 31E4 B6B7 CFDB 962D 4F1E C4AF`.

    sudo apt install apt-transport-https
    echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/ntfy.gpg] https://archive.ntfy.sh/apt stable main" \
      | sudo tee /etc/apt/sources.list.d/ntfy.list
    sudo apt update
    sudo apt install ntfy
    ntfy --help | head -3          # installed? (docs list v2.38.3 as current stable)

Don't use the old `archive.heckel.io` repository: the ntfy docs say it moved to `archive.ntfy.sh` in Sept 2025.

### A2. Configure it (loopback only, deny-all)

    sudo cp /etc/ntfy/server.yml /etc/ntfy/server.yml.orig       # keep the package default
    sudo cp /opt/tradingagents/deploy/ubuntu/ntfy-server.yml /etc/ntfy/server.yml

Leave `base-url` as the placeholder for now; you set it in B3. The file sets:

| Setting | Value | Why |
|---|---|---|
| `listen-http` | `127.0.0.1:8090` | Nothing off the machine can connect directly. |
| `behind-proxy` | `true` | Tailscale is the proxy. |
| `auth-default-access` | `deny-all` | Anonymous clients can do nothing. |
| `cache-file` | on disk | A `/kill` survives an ntfy restart. |
| `keepalive-interval` | `45s` | The Android app times out at 77 s. |
| `visitor-request-limit-exempt-hosts` | `127.0.0.1` | The local listener is never rate limited. |

**(check)** Find the user the package runs ntfy as, and make sure it owns the cache and auth directories:

    systemctl show ntfy -p User          # empty = root; otherwise e.g. "ntfy"
    sudo install -d -o <that-user> -g <that-user> /var/cache/ntfy /var/lib/ntfy    # skip if User is empty

**(check)** The docs disagree on the default daily message limit. Look it up:

    ntfy serve --help | grep -A2 visitor-message-daily-limit

### A3. Start it and prove it is private

    sudo systemctl enable --now ntfy
    sudo systemctl restart ntfy
    systemctl status ntfy --no-pager | head -5
    ss -ltnp | grep 8090

The `ss` line must show `127.0.0.1:8090`. If it shows `0.0.0.0` or `*`, stop and fix `listen-http`.

Then check that anonymous access is refused (deny-all works):

    curl -s -o /dev/null -w '%{http_code}\n' -d test http://127.0.0.1:8090/ta-cmd

Expect `403` (or `401`). If you get `200`, `auth-default-access` is not in effect: stop.

### A4. Users, rights, tokens

ntfy messages carry no sender identity, so **these rights are the authentication**. A token carries its user's
full rights, so each job gets its own user.

    sudo ntfy user add phone           # pick a long random password, not one you use anywhere else
    sudo ntfy user add ta-killbot      # these two never log in with their password; they use tokens
    sudo ntfy user add ta-digest

    sudo ntfy access phone ta-cmd rw
    sudo ntfy access phone ta-ops ro
    sudo ntfy access ta-killbot ta-cmd ro
    sudo ntfy access ta-killbot ta-ops wo
    sudo ntfy access ta-digest ta-ops wo

    sudo ntfy access                   # (check) with no arguments it should list every rule; compare with the above

**(check)** If `ntfy user` / `ntfy access` complain that they can't find the auth file, they aren't reading
`/etc/ntfy/server.yml`. Check `ntfy user --help` for the auth-file option.

Create the three tokens. Each prints a `tk_…` value that is shown once:

    sudo ntfy token add --label=killbot ta-killbot     # → TA_KILLBOT_TOKEN
    sudo ntfy token add --label=digest  ta-digest      # → TA_DIGEST_TOKEN
    sudo ntfy token add --label=pixel   phone          # → goes into the phone's KILL button (C3)

Never paste a token into a chat, a commit, or a command line that lands in shell history. The tests below read
it with `read -rs`.

### A5. Test the rights from the server

Each `read -rs` waits for you to paste a token; the paste doesn't echo.

    read -rs K; echo     # paste the ta-killbot token
    curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $K" -d x http://127.0.0.1:8090/ta-cmd   # expect 403: it may only READ commands
    curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $K" -d "killbot rights test" http://127.0.0.1:8090/ta-ops   # expect 200

    read -rs D; echo     # paste the ta-digest token
    curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $D" -d x http://127.0.0.1:8090/ta-cmd   # expect 403
    unset K D

### A6. Wire up the listener and the digest

    sudo install -m 0600 -o ta -g ta /opt/tradingagents/deploy/ubuntu/ops.env.example /etc/tradingagents/ops.env   # skip if it already exists
    sudoedit /etc/tradingagents/ops.env

Fill in `TA_KILLBOT_TOKEN` and `TA_DIGEST_TOKEN`. Keep any `ALERT_WEBHOOK_URL` you already have.

    sudo install -d -o ta -g ta /var/lib/tradingagents/ops
    cd /opt/tradingagents
    sudo cp deploy/ubuntu/ta-killbot.service deploy/ubuntu/ta-digest.service deploy/ubuntu/ta-digest.timer \
            deploy/ubuntu/ta-nightly.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now ta-killbot ta-digest.timer
    journalctl -u ta-killbot -n 5 --no-pager

Expect `ta-killbot: listening on ta-cmd; kill file /var/lib/tradingagents/KILL_SWITCH; …`.

    sudo -u ta bash -c 'cd /opt/tradingagents && TA_DATA_DIR=/var/lib/tradingagents/data KILL_SWITCH_PATH=/var/lib/tradingagents/KILL_SWITCH .venv/bin/python -m src.ops.digest --dry-run'

That prints today's digest and sends nothing.

---

## Part B — Tailscale on the server

### B1. Install and join your tailnet

Install from https://tailscale.com/download (Linux). Its one-liner is
`curl -fsSL https://tailscale.com/install.sh | sh`; read the script first if you prefer. Then:

    sudo tailscale up            # opens a login URL; sign in with the account you'll use on the phone
    tailscale status             # note this machine's name

### B2. Enable HTTPS names

In the Tailscale admin console (login.tailscale.com → **DNS**), turn on **MagicDNS** and **HTTPS Certificates**.

The machine's full name, `<machine>.<tailnet>.ts.net`, will appear in public certificate-transparency logs. If the
machine name gives anything away, rename it first (admin console → Machines → ⋯ → Edit machine name).

### B3. Publish ntfy to your tailnet only

    sudo tailscale serve --bg http://127.0.0.1:8090
    tailscale serve status

Expect `https://<machine>.<tailnet>.ts.net (tailnet only)` → `proxy http://127.0.0.1:8090`. `--bg` keeps the
setting across reboots. **Never** run `tailscale funnel` for this: that would put the kill path on the public
internet.

Then edit the config and restart ntfy:

    sudoedit /etc/ntfy/server.yml        # base-url: "https://<machine>.<tailnet>.ts.net"
    sudo systemctl restart ntfy

---

## Part C — the Pixel

It's your main phone and stays on. These steps make the tailnet connection and notifications survive Doze, without
routing your normal traffic anywhere.

### C1. Tailscale app

1. Install **Tailscale** from the Play Store, sign in with the **same account** as the server, and connect.
2. **Always-on, without a kill switch for your internet:** Settings → Network & internet → VPN → ⚙ next to
   Tailscale.
   - Turn on **Always-on VPN**.
   - Leave **Block connections without VPN** **off**. Otherwise a Tailscale outage cuts all your internet.
3. **No exit node:** in the Tailscale app, make sure no exit node is selected. Then only tailnet addresses
   (`100.x`, `*.ts.net`) go through Tailscale. Your browsing, banking and other apps go out normally.
4. **Battery:** Settings → Apps → Tailscale → App battery usage → **Unrestricted** (some versions call it "Allow
   background usage").
5. **Test:** in Chrome on the phone, open `https://<machine>.<tailnet>.ts.net`.
   - The ntfy web page loads, with a valid padlock: reachability and certificate are good.
   - Turn Tailscale off for a moment and reload: the page should fail. Turn it back on.

### C2. ntfy app (confirmations + daily digest)

1. Install **ntfy** from the Play Store (or F-Droid). The app uses Firebase only for ntfy.sh, never for a
   self-hosted server, so nothing goes through Google.
2. Allow notifications when Android asks.
3. **(check)** Add your login: Settings → **Manage users** → **+**. Enter service URL
   `https://<machine>.<tailnet>.ts.net`, user `phone`, and its password. If you don't find that menu, the app asks
   for credentials when you subscribe to a protected topic.
4. Subscribe: **+** → topic `ta-ops` → tick **Use another server** → `https://<machine>.<tailnet>.ts.net` →
   tick **Instant delivery** (it may say "in doze mode") → Subscribe.
   - A permanent "subscription service" notification appears. That's the foreground connection that delivers
     instantly; leave it.
   - Long-press it → turn off its *visibility* if you want. **Don't** turn off the service.
5. **Battery:** Settings → Apps → ntfy → App battery usage → **Unrestricted**. The docs say: without instant
   delivery, "messages may arrive with a significant delay".
6. **Keep P&L off the lock screen:** Settings → Notifications → Notifications on lock screen → turn off
   **Sensitive notifications** (or set ntfy to hide content on the lock screen).
7. **Optional: let a kill confirmation through Do Not Disturb.** Settings → Apps → ntfy → Notifications → the
   highest-priority channel → allow it to override Do Not Disturb.
   - Only urgent messages use it: the kill confirmation, the "KILL FAILED" alert, and (W8) a trader HALTED or
     REFUSED alert on `ta-trades`.
   - The digest is normal priority, or high if something needs attention.
8. **Test from the server** (the app's own *Send test notification* returns 403, which is correct: `phone` may
   only read `ta-ops`):

       read -rs K; echo     # paste the ta-killbot token
       curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $K" -d "phone test" http://127.0.0.1:8090/ta-ops; unset K

   It should appear on the phone within a second or two, screen locked or not.

Don't subscribe to `ta-cmd` in the ntfy app. You don't need to see your own commands echoed back, and the buttons
in C3 publish without it.

### C3. KILL and STATUS buttons (HTTP Shortcuts)

This is a dedicated button rather than typing into an app. It's one tap plus a confirmation, it works from the home
screen, and it uses the `pixel` token from A4. That token can only publish commands and read replies, and you can
revoke it alone.

1. Install **HTTP Shortcuts** (Play Store or F-Droid; open source).
2. Create a shortcut **KILL TRADING**:

   | Field | Value |
   |---|---|
   | Method | `POST` |
   | URL | `https://<machine>.<tailnet>.ts.net/ta-cmd` |
   | Request header | `Authorization` = `Bearer tk_…` (the `pixel` token) |
   | Request body | Custom text, `text/plain`: `/kill from phone` |
   | **(check)** Execution options | Turn on **Require confirmation** (one stray tap should not halt the trader). |
   | Response | Show a toast on success. |

3. Create a second shortcut **TRADING STATUS**: same URL and header, body `/status`, no confirmation needed.
4. Put both on the home screen (long-press a shortcut → *Place on home screen*, or use the app's widget).

You can add a reason after `/kill`, e.g. `/kill news spike`. The listener keeps the first 120 characters.

**Fallback (check):** if your ntfy app version can publish into a topic, you can also type `/kill` into a `ta-cmd`
subscription. The buttons are the supported path.

---

### C4. Trade alerts (`ta-trades`, W8)

Do this after README "Trade alerts (W8)" has created the `ta-trades` user and the `phone ta-trades ro` right.

1. In the ntfy app: **+** → topic `ta-trades` → **Use another server** → `https://<machine>.<tailnet>.ts.net` →
   **Instant delivery** → Subscribe. It uses the same `phone` login as `ta-ops`.
2. Expect one low-priority **"PAPER - trade alerts on"** within a few seconds of `ta-tradebot` starting.
3. Every paper fill then arrives as **opened / added / reduced / closed (tp | stop | exit)**. A closed trade shows
   its net P&L after fees and modelled slippage. A stop-out is high priority; a trader **HALTED** or **REFUSED** is
   urgent; DEGRADED, REDUCE_ONLY and the daily-loss pause are high.
4. **Separate it from kill confirmations:** long-press a `ta-trades` notification → its settings, and give the
   topic its own sound, or mute it. Muting `ta-trades` never mutes `ta-ops`.
5. You can't send anything to `ta-trades` from the phone (read-only, 403). Nothing on the server listens to it.

## Part D — the drill (do it once, with the trader stopped)

1. Stop the trader. Nothing can trade during the drill:

       sudo systemctl stop ta-trader

2. Tap **TRADING STATUS**. Within seconds, the ntfy app shows "TradingAgents status · kill switch: clear · listener
   up …".
3. Lock the phone and leave it for a minute so it can go into Doze. Then unlock, tap **KILL TRADING**, and
   confirm. Expect:
   - an urgent **KILL SWITCH TRIPPED** notification;
   - on the server, `cat /var/lib/tradingagents/KILL_SWITCH` shows `… phone-kill: from phone`.
4. Tap **KILL TRADING** again. Expect "Kill switch already tripped", and the file unchanged.
5. Tap **TRADING STATUS**. Expect "kill switch: TRIPPED" and the first line of the file.
6. Clear it **on the server** (the only way):

       sudo rm /var/lib/tradingagents/KILL_SWITCH

7. Test revocation:
   - `sudo ntfy token list phone`, then `sudo ntfy token remove phone tk_…` for the `pixel` token.
   - Tap **TRADING STATUS**: HTTP Shortcuts should show an error (401/403), and nothing arrives.
   - Create a new token (`sudo ntfy token add --label=pixel phone`) and paste it into both shortcuts.
8. Start trading again:

       sudo systemctl start ta-trader

Next morning, check that the digest arrived after the nightly review. If the review failed, it comes at 07:00 UTC.

---

## Everyday use

| You see / want | What it means / do |
|---|---|
| Urgent **KILL SWITCH TRIPPED** | The trader halts on its next check, about 1 s. It is not auto-restarted. |
| To resume after a kill | On the server: review why, `sudo rm /var/lib/tradingagents/KILL_SWITCH`, `sudo systemctl start ta-trader`. A recorded 15 % drawdown HALT also needs `--reset-state` (README step 7). |
| Urgent **KILL FAILED** | The listener couldn't create the file. Trading is **not** stopped. SSH in and run `touch /var/lib/tradingagents/KILL_SWITCH`. |
| No reply to a button | Is Tailscale connected on the phone? Then on the server: `systemctl status ta-killbot ntfy`, `tailscale serve status`. Use SSH + `touch` meanwhile. |
| Webhook alert "ta-killbot failed" | The listener has **stopped** and the phone kill is offline until you restart it. Exit 2 = token rejected (check `ops.env`); 3 = ntfy unreachable or rate limited for 10 min; 4 = kill file could not be created. Fix the cause, then `sudo systemctl restart ta-killbot`. |
| A `ta-trades` alert | A paper fill or mode change. Every message starts with `PAPER` (or `LIVE`), taken from the trader's own record. "now: equity" is the account when the alert was sent. The dashboard has the detail. |
| "N events while alerts were behind" | ntfy or the notifier was down. The summary covers everything missed; nothing was lost. |
| Webhook alert "ta-tradebot failed" | Trade alerts have **stopped**; trading is unaffected. Exit 2 = bad `ops.env` value, token rejected, or the cursor in `/var/lib/tradingagents/ops` cannot be written. Fix the cause, then `sudo systemctl restart ta-tradebot`. |
| Phone lost or stolen | `sudo ntfy token remove phone <pixel token>` and `sudo ntfy user del phone`. Remove the device in the Tailscale admin console. A thief could at most *stop* trading. |
| A `/kill` sent while the phone had no signal | It's sent once the phone reconnects. The listener ignores any command more than 10 minutes old, so a stale kill cannot re-trip a switch you've cleared. If you still need to stop trading, tap again. |

Cost on the phone: two always-on background connections (Tailscale and ntfy instant delivery), plus one digest a
day. Notifications are urgent only for a kill (or a failed kill). The digest is normal priority, or high when
something needs attention.
