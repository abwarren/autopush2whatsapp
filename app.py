"""autopush2whatsapp — panel + scheduler for preloaded WhatsApp messages.

Run:  python3 app.py   (panel on http://127.0.0.1:8088)
Data lives in data/schedule.json + data/log.jsonl (gitignored).
"""
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta

from flask import Flask, jsonify, render_template, request

from whatsapp_client import WhatsAppClient

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
SCHED_FILE = os.path.join(DATA_DIR, "schedule.json")
LOG_FILE = os.path.join(DATA_DIR, "log.jsonl")

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
GRACE_MIN = 10          # fire if up to 10 min late (app started slightly late)
SEND_RETRIES = 3
RETRY_DELAY_S = 120     # retry a failed send after 2 min

app = Flask(__name__)
client = WhatsAppClient()
lock = threading.Lock()          # guards schedule.json + sends
app_started_at = datetime.now()


def log_line(entry: dict):
    os.makedirs(DATA_DIR, exist_ok=True)
    entry = dict(entry, ts=datetime.now().isoformat(timespec="seconds"))
    with open(LOG_FILE, "a") as f:
        f.write(json.dumps(entry) + "\n")


def load_state():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(SCHED_FILE):
        return {"recipients": [], "entries": []}
    with open(SCHED_FILE) as f:
        return json.load(f)


def save_state(state):
    with open(SCHED_FILE, "w") as f:
        json.dump(state, f, indent=2)


def today_name():
    return datetime.now().strftime("%a")


# ---------- scheduler ----------

def scheduler_loop():
    while True:
        try:
            tick()
        except Exception as e:
            log_line({"kind": "scheduler_error", "error": str(e)[:300]})
        time.sleep(15)


def tick():
    now = datetime.now()
    today = today_name()
    with lock:
        state = load_state()
        recs = {r["id"]: r for r in state["recipients"]}
        changed = False
        for e in state["entries"]:
            if e["day"] != today:
                continue
            sched = datetime.strptime(e["time"], "%H:%M").replace(
                year=now.year, month=now.month, day=now.day
            )
            if sched > now:
                continue
            last = e.get("last_attempt")
            if last:
                last_dt = datetime.fromisoformat(last)
                # resolved today (sent/missed/failed): never re-process
                if last_dt.date() == now.date() and e.get("status") in ("sent", "missed", "failed"):
                    continue
                # retry cooldown: don't hammer failures faster than RETRY_DELAY_S
                if (now - last_dt) < timedelta(seconds=RETRY_DELAY_S):
                    continue
            # grace window: don't fire messages that are hours overdue (app was off)
            if (now - sched) > timedelta(minutes=GRACE_MIN) and app_started_at > sched + timedelta(minutes=1):
                e["status"] = "missed"
                e["last_attempt"] = now.isoformat(timespec="seconds")
                log_line({"kind": "missed", "entry_id": e["id"], "time": e["time"], "message": e["message"][:80]})
                changed = True
                continue
            # due — send (with retries)
            rec = recs.get(e["recipient_id"])
            if rec is None:
                e["status"] = "failed"
                e["last_error"] = "recipient deleted"
                e["last_attempt"] = now.isoformat(timespec="seconds")
                changed = True
                continue
            attempts = e.get("attempts", 0) + 1
            e["attempts"] = attempts
            e["last_attempt"] = now.isoformat(timespec="seconds")
            res = client.send(rec, e["message"])
            if res["ok"]:
                e["status"] = "sent"
                e["last_error"] = None
                log_line({"kind": "sent", "entry_id": e["id"], "recipient": rec["label"], "message": e["message"][:80]})
            elif attempts < SEND_RETRIES:
                e["status"] = "retry"
                e["last_error"] = res["detail"]
                # keep due; next attempt happens after RETRY_DELAY_S cooldown
                log_line({"kind": "retry", "entry_id": e["id"], "error": res["detail"][:200]})
            else:
                e["status"] = "failed"
                e["last_error"] = res["detail"]
                log_line({"kind": "failed", "entry_id": e["id"], "error": res["detail"][:200]})
            changed = True
        if changed:
            save_state(state)


# ---------- routes ----------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/state")
def api_state():
    with lock:
        state = load_state()
    return jsonify(state)


@app.route("/api/status")
def api_status():
    return jsonify({"wa": client.status()})


@app.route("/api/reconnect", methods=["POST"])
def api_reconnect():
    def job():
        st = client.reconnect()
        log_line({"kind": "reconnect", "state": st})
    threading.Thread(target=job, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/recipients", methods=["POST"])
def api_add_recipient():
    data = request.get_json(force=True)
    label = (data.get("label") or "").strip()
    rtype = (data.get("type") or "").strip()
    value = (data.get("value") or "").strip()
    if not label or not rtype or not value:
        return jsonify({"ok": False, "error": "label/type/value required"}), 400
    if rtype not in ("phone", "group", "invite"):
        return jsonify({"ok": False, "error": "type must be phone|group|invite"}), 400
    with lock:
        state = load_state()
        state["recipients"].append({"id": uuid.uuid4().hex[:8], "label": label, "type": rtype, "value": value})
        save_state(state)
    return jsonify({"ok": True})


@app.route("/api/recipients/<rid>", methods=["DELETE"])
def api_del_recipient(rid):
    with lock:
        state = load_state()
        state["recipients"] = [r for r in state["recipients"] if r["id"] != rid]
        save_state(state)
    return jsonify({"ok": True})


@app.route("/api/schedule", methods=["POST"])
def api_add_entry():
    data = request.get_json(force=True)
    rid = (data.get("recipient_id") or "").strip()
    day = (data.get("day") or "").strip()
    tm = (data.get("time") or "").strip()
    msg = (data.get("message") or "").strip()
    if day not in DAYS:
        return jsonify({"ok": False, "error": f"day must be one of {DAYS}"}), 400
    try:
        datetime.strptime(tm, "%H:%M")
    except ValueError:
        return jsonify({"ok": False, "error": "time must be HH:MM (24h)"}), 400
    if not rid or not msg:
        return jsonify({"ok": False, "error": "recipient and message required"}), 400
    with lock:
        state = load_state()
        if not any(r["id"] == rid for r in state["recipients"]):
            return jsonify({"ok": False, "error": "recipient not found"}), 400
        state["entries"].append({
            "id": uuid.uuid4().hex[:8],
            "recipient_id": rid,
            "day": day,
            "time": tm,
            "message": msg,
            "status": "pending",
            "attempts": 0,
        })
        save_state(state)
    return jsonify({"ok": True})


@app.route("/api/schedule/<eid>", methods=["DELETE"])
def api_del_entry(eid):
    with lock:
        state = load_state()
        state["entries"] = [e for e in state["entries"] if e["id"] != eid]
        save_state(state)
    return jsonify({"ok": True})


@app.route("/api/send-now", methods=["POST"])
def api_send_now():
    data = request.get_json(force=True)
    rid = (data.get("recipient_id") or "").strip()
    msg = (data.get("message") or "").strip()
    with lock:
        state = load_state()
        rec = next((r for r in state["recipients"] if r["id"] == rid), None)
    if rec is None:
        return jsonify({"ok": False, "error": "recipient not found"}), 400
    if not msg:
        return jsonify({"ok": False, "error": "message empty"}), 400
    res = client.send(rec, msg)
    log_line({"kind": "send_now", "recipient": rec["label"], "ok": res["ok"], "detail": res["detail"][:200]})
    return jsonify({"ok": res["ok"], "detail": res["detail"]})


@app.route("/api/log")
def api_log():
    if not os.path.exists(LOG_FILE):
        return jsonify([])
    with open(LOG_FILE) as f:
        lines = [json.loads(l) for l in f if l.strip()]
    return jsonify(lines[-50:])


if __name__ == "__main__":
    os.makedirs(DATA_DIR, exist_ok=True)
    threading.Thread(target=scheduler_loop, daemon=True).start()
    threading.Thread(target=lambda: (client.connect(), None), daemon=True).start()
    print(f"[panel] http://127.0.0.1:8088  (data: {DATA_DIR})")
    app.run(host="127.0.0.1", port=8088, debug=False, use_reloader=False)
