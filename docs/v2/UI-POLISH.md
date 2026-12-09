# UI polish pass (v2 frontend)

Branch `ui-polish`, from `cc63c23`. Scope: `frontend/` only (the customer chat, the WhatsApp simulator, the
inspector with its metrics, and the approver page). `ui/`, `api/`, `site/` and `backend/` are untouched; the API
contract and the behaviour are unchanged. This is presentation, states and accessibility.

## 1. Design plan

**Subject.** An operator's console for a WooCommerce support agent: a customer chats on one side; on the other, a
recorder shows what the agent did on each turn (guardrails, cache, tools, cost) and which refunds wait for a person.
The audience is the person judging the agent (an operator, or a client reading a portfolio); the screen's job is to
make every automated step visible and every risky one visibly gated.

**Concept: the harbour console and its flight recorder.** One flat, deep harbour-blue band names the screen on both
apps; everything below is quiet paper and white working surfaces. The one loud element is the inspector's event rail:
a recorder strip where each event has a coloured spine *and* a written kind tag, so the colour is never the only
signal.

### Tokens

| Name | Hex | Role |
|---|---|---|
| Harbour | `#14324a` | The title band, primary buttons, selected tab |
| Mist paper | `#eef2f5` | The page and the inspector's ground |
| Panel | `#ffffff` | Working surfaces: the chat pane, refund cards, rail rows |
| Ink | `#13212c` | Text |
| Ink soft | `#475663` | Secondary text (7.6:1 on white) |
| Rule / Rule strong | `#c9d3db` / `#7d8d9a` | Dividers / form-control borders (3.4:1 on white, 3.0:1 on the paper ground; meets 1.4.11) |
| Focus | `#1a64a8` (amber `#ffc861` on the band) | A 2 px ring with a 2 px offset |

Event kinds (all at least 5:1 on white and on the paper): guard `#94500a`, cache `#5a49b5`, tool `#0a716c`, approval
`#ad1f57`, error `#b42318`, result `#56636e`, approved `#1d6b3a`.

**Type.** Bahnschrift (Windows' DIN) for the band title, section heads and the metric numerals: DIN is the face of
signage and instruments, which is what the readouts are. Fallbacks: DIN Alternate (macOS), then the system UI face,
so a Mac or Linux visitor sees a clean grotesque, not a broken page. Body text stays in the system UI face (Segoe UI
Variable on Windows). No web fonts: the CSP is `font-src 'self'` and nothing is fetched from a CDN. Scale: 13, 15,
18, 22, 28 px (a 1.2 ratio), tabular numerals everywhere.

**Shape.** No shadows and no gradients. Radius follows hierarchy: 6 px controls, 12 px chat bubbles, square rail rows
(a strip, not cards). Borders appear only where they separate things.

### Layout

```
Desktop (>= 900 px)                                    Mobile (375 px)
+----------------------------------------------------+ +-------------------------+
| HARBOUR BAND: Support agent inspector | synthetic  | | BAND: title             |
+-----------------------+----------------------------+ |  synthetic data note    |
| Customer side (white) | Inspector (mist paper)     | +-------------------------+
|  customer [select]    |  Cost | Turns | Cache hits | | customer                |
|  [Start session]      |  Approval queue            | | [select.............]   |
|  [Web chat][WhatsApp] |  What the agent did        | | [Start session......]   |
|  status line          |   Turn 2                   | | [Web chat][WhatsApp]    |
|  thread               |   |Tool  | Tool call (ok)  | | thread                  |
|  composer             |   |Result| Finished: ...   | | composer                |
+-----------------------+----------------------------+ | Inspector (stacked)     |
                                                       +-------------------------+
```

Everything is left-aligned; numerals align on their baseline. The approver page uses the same band and a single
56 rem column of refund cards: order and amount first, the dates and any earlier rejection next, then the code
field and the two decisions.

### Review against the brief (what I revised)

- *First idea: a gradient title band with a soft card under each pane.* That is the generic SaaS kit. Revised to
  one flat band and flat surfaces, with no shadows.
- *First idea: all-caps tracked kind labels on the rail.* That is template chrome. Revised to sentence-case tags in
  the DIN face, which carry the event kind in words (the no-colour-only requirement) rather than decorate.
- *Mono for every small label.* Kept mono only for real identifiers (tool names, order ids, customer ids), where it
  says "this is a code".
- The existing quiet-instrument direction was sound, and the rail colours already had meaning; the pass makes them
  consistent and accessible instead of replacing them.

## 2. What changed

**One style for every screen.** Shared tokens in `frontend/src/styles.css`; the approver page, which had raw hex
and unstyled controls, now uses the same band, fields, buttons and notices as the chat side. The approval-decision
notices and the approval-queue rows use the token colours, and a queue row's spine turns green or red once a person
approves or rejects it (the text already says which).

**States, per screen and per fetch.**

| Screen / fetch | Loading | Empty | Error |
|---|---|---|---|
| Customer list (`/sessions/demo/customers`) | "Loading synthetic customers…" with a spinner; picker and Start disabled | "No synthetic customers in the database yet", with the seed command | Alert with the api's message plus "Fix that, then reload this page" |
| Web chat thread (WebSocket) | "Connecting to the agent…" / "Reconnecting…"; typing dots with a text alternative | Says the next step for each connection state: pick a customer, ask a question, or start a new session | Unchanged alert with "Start a new session" (the empty line steps aside) |
| WhatsApp simulator (`/simulate`) | Typing dots, now with "Webhook is processing" for screen readers | "No simulated messages yet. Send one to see the reply the webhook stores." | Unchanged alert |
| Inspector: queue, timeline, meters | Per-turn "running" tag (unchanged) | Dashed empty-state boxes for the queue and the timeline; the cost caption reads "no turns yet" | Error rows on the rail, now tagged "Error" |
| Approver page (`/approvals`, `/admin/refunds/review`) | "Loading the refunds…"; `aria-busy` on main | A prompt before the first load; "Nothing is waiting" and "Nothing to review" | Alert (unchanged role); the prompt steps aside |

**Responsive.** The breakpoints are 900 px (the panes stack) and 560 / 480 px (the picker stacks, the rail tag
narrows, the queue rows and refund cards reflow, the padding tightens). Before, the customer picker collapsed to a
sliver at 375 px (see `before/mobile-chat-375.png`).

**Accessibility.**
- Landmarks: the band is the banner on both apps, plus main. A skip link goes to the inspector.
- Tabs follow the WAI-ARIA pattern: arrow keys, Home and End move between them, and only the selected tab is in the
  tab order.
- The scrolling conversation, the WhatsApp log and the inspector pane are focusable, so a keyboard user can scroll
  them.
- Focus ring: 2 px with a 2 px offset everywhere (amber on the dark band).
- No colour-only signals:
  - every rail row names its kind ("Guardrail", "Tool", "Approval"…);
  - the connection dot changes shape as well as colour, and the status word sits next to it;
  - the queue colours repeat the text;
  - "Rejected before" is a labelled line.
- Contrast: every text colour is at least 5:1 on its background (body 16:1, secondary 7.6:1). Form-control borders
  went from 1.5:1 to 3.4:1 on white (3.0:1 on the paper ground; WCAG 1.4.11 asks 3:1). Placeholders use the secondary ink (7.6:1).
- Refund cards: a heading per refund, with the dates as a labelled list.

**Not changed:** the API contract, `src/lib/` (api, socket, reducer, events, format), every message the app sends,
and every role, label and test id the specs use.

**New dev dependency:** `@axe-core/playwright` 4.14.1, pinned exact (dev only, not in the bundle). It and `axe-core`
are MPL-2.0. It is the standard way to run axe inside Playwright; writing axe's rules by hand would be worse. There
are no new runtime dependencies.

## 3. Before and after

| | Before | After |
|---|---|---|
| Chat and inspector | ![](screenshots/before/inspector.png) | ![](screenshots/inspector.png) |
| Refund queued | ![](screenshots/before/approval.png) | ![](screenshots/approval.png) |
| WhatsApp (simulated) | ![](screenshots/before/whatsapp.png) | ![](screenshots/whatsapp.png) |
| Approver page | ![](screenshots/before/approver-1440.png) | ![](screenshots/approver.png) |
| 375 px chat | ![](screenshots/before/mobile-chat-375.png) | ![](screenshots/mobile-chat.png) |
| 375 px approver | ![](screenshots/before/approver-375.png) | ![](screenshots/mobile-approver.png) |

Listing images (Upwork 4:3 and LinkedIn 1.91:1): `screenshots/listing-1600x1200.png`,
`screenshots/listing-1200x627.png`. Everything on screen is synthetic: fixture customers and orders, the offline
template model (USD 0), the simulated WhatsApp channel. Every frame shows a "synthetic" label (the band, or the
picker hint on the cropped `chat.png`). The approver token is in a password field and is never shown in clear. The
four README filenames are unchanged, so existing links still work. `npm run e2e:screenshots` regenerates them all.

## 4. Checks

Run from the worktree with an offline model, no key, Postgres 55432 and Redis 56379. The api was on 8022 and the
built frontend on vite preview 5192, because 5182 was held by another process. The approver page ran on 5183.

| Check | Result |
|---|---|
| `npm test` (Vitest) | 129 passed (108 before; 21 new) |
| `npm run lint` | clean (0 warnings) |
| `npm run typecheck`, `npm run typecheck:e2e` | clean |
| `npm run build`, `npm run build:admin` | built |
| `npm run e2e` (Playwright) | 21 passed, 0 retries (11 existing + 10 new); then `e2e/a11y.e2e.ts` after 4 more scans and the copy fix: 14 passed, 0 retries |

The existing 11 E2E tests passed unchanged on the untouched code first (the baseline), then again after the pass. No
selector or assertion in an existing spec was changed.

New E2E file `e2e/a11y.e2e.ts`, 14 tests:
- axe with the WCAG 2.0, 2.1 and 2.2 A/AA tags, no rule disabled. It runs at 375 px and at 1440 px on:
  - the chat side before a session, after a turn, and on the WhatsApp tab;
  - a guardrail turn handed to a person (the injection text from `errors.e2e.ts`);
  - a failed login (mocked), with its alert and "Start a new session";
  - the api down at load;
  - an empty customer list;
  - the approver page: the prompt, loaded lists (mocked, synthetic) and a refused token.
- No sideways scroll at 375 px.
- A visible focus ring (outline of 2 px or more).
- Tab order: skip link, customer, Start, the selected tab, the conversation, the message box.
- The skip link moves the focus to the inspector.

New Vitest cases:
- App: loading, empty and error states of the customer list; tab keys; landmarks and the skip link.
- ChatPanel: the empty line for each connection state; a text alternative for the typing dots; a focusable thread.
- WhatsApp: the empty log and the processing state.
- Inspector: a kind tag on each rail row.
- Approver: the prompt, loading (`aria-busy`), the empty lists, the error, and the card structure.

## 5. Accessibility findings

**Baseline (before), from automated checks.** axe with the same WCAG tags found **0 violations** on the old UI, at
both widths, on the chat side, the WhatsApp tab and the approver page. There was no horizontal overflow. The real
problems were ones axe does not test:

1. Form-control borders at 1.5:1, below the 3:1 that 1.4.11 asks for (the select, the textarea and the approver
   inputs).
2. The scrolling conversation and inspector pane could not be reached by keyboard. axe flags this only when the
   content overflows at scan time.
3. The typing indicator was a `span` with `aria-label` and no role. Screen readers ignore that, so "Agent is
   answering" was never announced. axe did not see it because the dots are gone by the time the scan runs.
4. The two tabs sat in the tab order separately, with no arrow-key support (WAI-ARIA tabs pattern).
5. Colour carried the meaning of the rail kind for guard rows, whose titles do not name the kind. The connection
   dot was colour only, though the status word sits next to it.
6. The approver page had no banner landmark, no heading per refund, and one run-on sentence per refund (amount,
   dates and warning together). At 375 px the customer picker collapsed to a sliver.

**After.** All six are fixed; see section 2. axe: 0 violations on every scanned state at both widths (enforced by
`e2e/a11y.e2e.ts`). Not scanned by axe: a queued refund with its decision notice (it would use up a refund order on
each run) and the brief connecting and typing moments. They use the same tokens and markup patterns as the scanned
states.

**Still open (manual checks not automated here).**
- Screen-reader passes with NVDA and VoiceOver were not run.
- `aria-live` on the whole conversation list may be verbose while a reply streams. Changing that is a behaviour
  decision, so it is left as it was.
- The approver page's dates use the browser locale (unchanged).
- The approver screenshots show the pending refunds left in the shared dev database, including some with expired
  codes. `approver.png` and `listing-1200x627.png` clip the last card or row at the frame edge, which is deliberate.
- The DIN face (Bahnschrift) exists on Windows only. Mac uses DIN Alternate; Linux falls back to the system UI face.

**Process note.** The task said to use no subagents, so the CLAUDE.md step "tester and reviewer agents before done"
was not run. The checks above stand in for it.
