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
| Rule / Rule strong | `#c9d3db` / `#7d8d9a` | Dividers / form-control borders (3.4:1, meets 1.4.11) |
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
