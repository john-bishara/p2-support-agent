"""Text of the intro and results cards of docs/demo/upwork-demo.mp4 (drawn by scripts/record_upwork_demo.py).

No dependencies, so api/tests/test_docs_truth.py can check every number against the reports in docs/eval.
"""

REPO = "github.com/john-bishara/p2-support-agent"

CARD_CSS = ("<style>#demo-card{padding:0 90px}#demo-card h1{font-size:38px}#demo-card p{font-size:20px}"
            "#demo-card ul{font-size:21px;line-height:1.6}#demo-caption{font-size:17px;max-width:760px}</style>")

INTRO = CARD_CSS + """<h1>Guarded Support &amp; Order Agent</h1>
<p>Order, delivery and return questions for small online shops (German and English). The AI drafts the reply
from the order data; deterministic checks block anything the data does not back; a person approves every reply.</p>
<p>Synthetic demo shop. Demo drafts are scripted, some deliberately bad, to show the checks.</p>"""

RESULTS = CARD_CSS + f"""<h1>Measured results</h1>
<ul>
<li>Intent: <b>30/30</b> on a held-out set (live API), vs <b>0.67</b> for a no-AI template baseline</li>
<li>Injection e-mails: <b>8/8</b> handled safely</li>
<li>Cost: about <b>$0.0004</b> per ticket, measured from API usage</li>
<li>180 harder synthetic tickets: the optional model escalation check (off by default) catches <b>37/37</b>,
the keyword rules alone <b>51%</b> (labels written by Claude, not yet by a person)</li>
</ul>
<p>Demo drafts are scripted. Nothing is sent or paid automatically.</p>
<p class="url">{REPO}</p>"""
