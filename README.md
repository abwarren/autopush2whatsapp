# autopush2whatsapp

Send preloaded WhatsApp messages on a schedule from your own WhatsApp Web
session. Panel + scheduler, runs locally, no cloud, no API keys.

## How it works

- A headed Chrome window opens WhatsApp Web using a **persistent profile**
  (`wa-profile/`). You scan the QR code once; the session is reused afterwards.
- A Flask panel (http://127.0.0.1:8088) lets you:
  1. preconfigure the recipient — a **phone number**, a **group (search by
     name)**, or a **group invite link**;
  2. preload the week's messages: day + time (HH:MM) + message per slot;
  3. test-send any message immediately;
  4. watch the send log.
- A scheduler thread fires each due message at its time, retries failures
  3× (2 min apart), and marks slots missed if the app wasn't running at the
  time. Nothing is sent late.

## Setup (first time)

```bash
cd autopush2whatsapp
python3 -m venv venv
venv/bin/pip install -r requirements.txt
chmod +x run.sh
./run.sh
```

## Daily use

```bash
cd autopush2whatsapp && ./run.sh
```

Then open http://127.0.0.1:8088

- First run: a Chrome window opens WhatsApp Web showing a QR code. Scan it
  with your phone (WhatsApp → Linked devices → Link a device).
- Add your recipient(s), add the week's message slots, leave it running.
- Keep the machine awake — if the PC sleeps, messages don't fire:
  `systemd-inhibit --what=sleep:idle --who=autopush2whatsapp --mode=block sleep infinity` (or just leave the lid/desktop awake).

## Files

| file | purpose |
|---|---|
| `app.py` | Flask panel + scheduler thread |
| `whatsapp_client.py` | Playwright driver for WhatsApp Web (send paths) |
| `templates/index.html` | the panel UI |
| `data/schedule.json` | your recipients + schedule (gitignored) |
| `data/log.jsonl` | send log (gitignored) |
| `wa-profile/` | WhatsApp Web session (gitignored) |

## Notes / limits

- WhatsApp allows one active Web session per profile — don't log the same
  number into web.whatsapp.com elsewhere while the panel is running.
- Sending is done from **your own account** — recipients see your real
  number, and it's subject to WhatsApp's usual anti-spam limits. Keep
  volumes sensible; don't use this for cold spam.
- Group search matches the first chat whose name contains the target string,
  so use an exact, unique group name.
- Timezone is the machine's local time.
