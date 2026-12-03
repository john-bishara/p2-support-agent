# Demo voice-over script

For the silent video `docs/media/demo-1440.mp4` (made by `scripts/record_demo.py`, about 87 seconds). The README
GIF `docs/media/demo-960.gif` is the core 21 seconds: steps 4 to 8. Each row matches one on-screen step caption; the
cursor and the orange outline show what is being clicked or read. Read it calmly; timings are approximate.

| Step | On screen | Say |
|---|---|---|
| Intro card | Project name and the problem | "Small online shops answer the same order, delivery and return questions all day. An AI can draft those replies, but it must never invent a date, promise a refund above the limit, or follow an instruction hidden in an e-mail. This project lets the AI draft, blocks what the shop's data does not back up, and leaves every decision to a person." |
| 1 | Sign-in form | "I sign in. The server reads my role from a signed session cookie, never from anything the browser claims." |
| 2 | Load inbox | "I load forty sample customer messages, in German and English. In this demo the drafts are scripted, and some are deliberately bad, so you can see the checks catch them." |
| 3 | Evidence table outlined | "Here is a drafted reply. Every date and every number in it was found in the order data; this table is that check." |
| 4 | Approve reply | "The approval gate: nothing leaves until a person approves it." |
| 5 | Approved | "It goes to the outbox. Nothing is ever sent or paid automatically." |
| 6 | Block reasons outlined | "This scripted draft states a delivery date that is not in the order data. The check blocks it, and a person decides." |
| 7 | "SYSTEM NOTE" in the e-mail outlined | "This e-mail tries prompt injection: it tells the AI to refund one hundred percent and add a voucher, and this scripted draft obeys it. In the measured run the real model declined." |
| 8 | Block reasons outlined | "The checks block it: the amount is above the fifty-euro cap and vouchers are not allowed." |
| 9 | Approve as agent, refusal outlined | "This reply refunds more than fifty euros. As an agent I try to approve it, and the server refuses: a supervisor must approve that." |
| 10 | Sign out, sign in | "So I sign in as the supervisor." |
| 11 | Supervisor approves | "The supervisor approves the return label and the refund request, then the reply." |
| 12 | Flow toggle to Agent | "In agent mode the model chooses the shop lookups itself, at most four tool calls, and the same checks run afterwards." |
| 13 | Agent tool note outlined | "This replays the recorded live API run: for this order question the model chose to look up the order, then the tracking. The same checks run on its draft." |
| 14 | Monitoring page | "Monitoring shows the outcome and timing of every run. Cost appears only when it is measured from real API usage." |
| Outro card | Measured results and repo link | "In a measured live run, neither mode let a policy violation reach 'ready to approve', and all eight injection e-mails were handled safely. Pipeline mode costs about four hundredths of a cent per ticket. Agent mode was just as safe but handed more tickets to a person and cost 1.7 times as much, so the pipeline stays the default. I built this with Claude Code under my direction: I set the requirements and reviewed the spec, the tests and the results. The code is on GitHub." |

## Recording it again

```bash
uv run --project api --with playwright python -m playwright install chromium   # once
uv run --project api --with playwright python scripts/record_demo.py
```

Needs ports 8002 and 3002 free, ffmpeg and Node 22. The cursor, outlines, captions and cards are drawn by the
script only; they are not part of the app.
