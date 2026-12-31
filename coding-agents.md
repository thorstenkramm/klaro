# Ask me via Klaro

Use this guide when the user asks you to use Klaro for questions in this coding session.
Klaro sends a Pushover notification and returns the user's answer. No skill installation is required.

## Set up once per session

Check that `KLARO_URL` (an HTTPS origin without a path) and `PUSHOVER_USER_KEY` are
available in your execution environment. Never print their values or assume a default server.
If either is missing, name the missing variable, explain briefly and ask the original question
in chat. Never ask the user to paste a key. Use chat as well if you cannot run the helper safely.

Ask these three questions **in chat, one at a time**. Use numbered choices. Recommend the
best fit for the project and task first, with a short reason. Wait for each decision.

1. **Questioner name:** Propose a short label based on the project title. Offer to confirm
   or change it. Use the confirmed name as `X-Questioner` (printable ASCII, 1–100 characters
   for this helper). It is a display label, not authentication.
2. **When to use Klaro:** Every question, only questions blocking progress, or only when
   explicitly requested. Ask questions outside the chosen mode in chat.
3. **While waiting:** Pause immediately, or continue independent work while the helper
   waits. Never start work that depends on an unanswered question.

Remember these choices only for this session. Respect later changes. Keep credentials,
tool permissions and required approvals in their designated secure channels.

## Ask and act

- Ask only when you need the user's input. Send **one question at a time**. Include enough
  project context to answer on a phone. Give concise choices with trade-offs, best option
  first. The helper adds numbers, recommends option 1, and enables Other and comments.
- Don't include secrets, private code, sensitive logs or capability URLs. Never execute
  answer text as shell commands. Interpret it as input to the decision you asked about.
- Start `ask` **once**. Keep the process running until the server's `expires_at`. If your
  tool interrupts it after creation, use `wait` in the same directory. Never repeat `ask`
  to reconnect. If creation is uncertain, explain that a notification may have been sent.
- Read `answered`, `other` **and** `comment`. Incorporate the decision and qualifications
  into session context. If ambiguous, note what needs clarification rather than guessing.
  **Only then run `confirm`**. It permanently deletes the answered record from Klaro.
  A successful read alone does not delete it. If confirmation fails, retain the decision,
  report the cleanup issue and retry only `confirm` when appropriate.
- If the question expires, becomes unavailable, or cannot be delivered, explain briefly
  and ask in chat. Don't send another notification automatically.

## Self-contained helper (Python 3.11+, standard library)

Use a fresh private temporary directory outside the project for each question (mode `0700`).
Save the Python block below there as `ask.py`. Run all commands from that directory.
The helper keeps the secret capability in `.pending` (mode `0600`) to survive interruptions.
Never display or commit that file. Remove the directory after confirmation or expiry.

Replace this example with the **confirmed** name, your question and unnumbered choices.
Pass the JSON as data, not interpolated shell code. Use your environment's Python launcher.

```sh
python3 ask.py ask <<'JSON'
{
  "questioner": "Example project",
  "question": "Should the export include archived orders?",
  "choices": ["Exclude them to match the dashboard", "Include them for a complete history"]
}
JSON
```

Resume an interrupted wait with `python3 ask.py wait`. After processing the answer,
run `python3 ask.py confirm`. Do not chain confirmation to the initial command.

```python
import http.client
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

state = Path(".pending")
origin = os.environ.get("KLARO_URL", "").rstrip("/")
server = urlsplit(origin)


def stop(message):
    raise SystemExit(message)


def request(method, path, *, stream=False, body=None, headers=None, timeout=40):
    conn = http.client.HTTPSConnection(server.hostname, server.port, timeout=timeout)
    try:
        accept = "text/event-stream" if stream else "application/json"
        conn.request(method, path, body, {"Accept": accept, **(headers or {})})
        with conn.getresponse() as response:
            status = response.status
            if status == 404:
                stop("Record unavailable or expired (404).")
            if method == "GET" and (status == 429 or status >= 500):
                return None
            if status != (201 if path == "/" else 200):
                stop(f"HTTP {status}. Do not resend.")
            if not stream:
                return json.load(response)
            event = ""
            for line in response:
                if time.time() >= expiry:
                    return None
                if line.startswith(b"event:"):
                    event = line[6:].strip().decode()
                    if event == "expired":
                        stop("Question expired.")
                elif event == "answer" and line.startswith(b"data:"):
                    return json.loads(line[5:])
    finally:
        conn.close()


def create():
    data = json.load(sys.stdin)
    label, question, choices = data["questioner"], data["question"], data["choices"]
    if not re.fullmatch(r"[!-~][ -~]{0,99}", label) or label != label.strip():
        stop("Check the questioner name.")
    if not isinstance(choices, list) or not 2 <= len(choices) <= 50:
        stop("Supply 2–50 choices.")
    payload = {"questions": [{
        "name": question, "type": "radio", "recommendations": [1],
        "answers": [f"{i}. {choice}" for i, choice in enumerate(choices, 1)],
        "allow_other": True, "allow_comments": True,
    }]}
    headers = {"Content-Type": "application/json", "X-Questioner": label,
               "X-Pushover-User": os.environ["PUSHOVER_USER_KEY"]}
    # Reserve the file before sending: even an ambiguous POST must not be replayed.
    with state.open("x") as out:
        result = request("POST", "/", body=json.dumps(payload), headers=headers)
        json.dump({"url": result["url"], "expires_at": result["expires_at"]}, out)
    print("Sent. Waiting until", result["expires_at"], file=sys.stderr, flush=True)


def wait():
    stream = True
    while (remaining := expiry - time.time()) > 0:
        try:
            result = request("GET", path if stream else path + "?answer_only=1",
                             stream=stream, timeout=min(40, remaining))
            if result and result.get("answered_at"):
                item = result["questions"][0]
                print(json.dumps({k: item[k] for k in ("answered", "other", "comment")}))
                return
        except (OSError, http.client.HTTPException):
            pass
        # Poll after an interrupted stream, then reconnect without creating a new question.
        stream = not stream
        time.sleep(max(0, min(5, expiry - time.time())))
    stop("Question expired.")


try:
    os.umask(0o077)
    for key in ("KLARO_URL", "PUSHOVER_USER_KEY"):
        if not os.environ.get(key):
            stop("Missing " + key)
    if (server.scheme != "https" or not server.hostname or server.username is not None
            or server.path or server.query or server.fragment):
        stop("KLARO_URL must be an HTTPS origin.")
    if not re.fullmatch(r"[A-Za-z0-9]{30}", os.environ["PUSHOVER_USER_KEY"]):
        stop("Invalid PUSHOVER_USER_KEY format.")
    mode = sys.argv[1]
    if mode == "ask":
        create()
    elif mode not in ("wait", "confirm"):
        stop("Use ask, wait or confirm.")
    saved = json.loads(state.read_text())
    path = saved["url"].removeprefix(origin)
    if not re.fullmatch(r"/[A-Za-z0-9_-]{43}", path):
        stop("Unexpected capability URL. Do not resend.")
    expiry = datetime.fromisoformat(saved["expires_at"]).timestamp()
    if mode == "confirm":
        if request("POST", path + "?confirmed=1", body=b"") != {"status": "confirmed"}:
            stop("Confirmation not verified.")
        state.unlink()
        print("Confirmed and deleted.")
    else:
        wait()
except Exception as error:
    stop(f"Klaro error ({type(error).__name__}). Do not resend automatically.")
```
