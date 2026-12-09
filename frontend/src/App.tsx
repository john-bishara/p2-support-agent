import { useEffect, useState, type KeyboardEvent } from "react";
import { ChatPanel } from "./chat/ChatPanel";
import { useChatSession, type SessionDeps } from "./chat/useChatSession";
import { WhatsAppSimulator } from "./chat/WhatsAppSimulator";
import { InspectorPanel } from "./inspector/InspectorPanel";
import type { DemoCustomer } from "./lib/api";

type Tab = "web" | "whatsapp";
const TABS: Tab[] = ["web", "whatsapp"];
const TAB_ID: Record<Tab, string> = { web: "tab-web", whatsapp: "tab-wa" };

/** Arrow keys, Home and End move between the tabs (the WAI-ARIA tabs pattern); only the selected tab is in the tab order. */
function tabKeyHandler(tab: Tab, setTab: (t: Tab) => void) {
  return (e: KeyboardEvent<HTMLButtonElement>) => {
    const i = TABS.indexOf(tab);
    const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: TABS.length - 1 }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    const target = TABS[(next + TABS.length) % TABS.length] ?? tab;
    setTab(target);
    document.getElementById(TAB_ID[target])?.focus();
  };
}

function CustomerHint({ customers, loadError, customer }: { customers: DemoCustomer[] | null; loadError: string | null; customer?: DemoCustomer }) {
  if (loadError) return null;
  if (!customers) return <p className="empty empty--loading">Loading synthetic customers…</p>;
  if (customers.length === 0) {
    return <p className="empty">No synthetic customers in the database yet. Seed it (python -m support_v2.db.seed), then reload this page.</p>;
  }
  return (
    <p className="picker__hint hint">
      {`${customers.length} synthetic customers (simulated data).`}
      {customer && customer.order_ids.length > 0 && (
        <>
          {" "}
          Orders of {customer.customer_id}: <code>{customer.order_ids.join(", ")}</code>
        </>
      )}
    </p>
  );
}

export function App(deps: SessionDeps) {
  const { api } = deps;
  const [customers, setCustomers] = useState<DemoCustomer[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [picked, setPicked] = useState("");
  const [activeCustomer, setActiveCustomer] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("web");
  const session = useChatSession(deps);
  const onTabKey = tabKeyHandler(tab, setTab);

  useEffect(() => {
    let live = true;
    api
      .customers()
      .then((list) => {
        if (!live) return;
        setCustomers(list);
        setPicked((p) => p || list[0]?.customer_id || "");
      })
      .catch((err: unknown) => live && setLoadError(err instanceof Error ? err.message : "Could not load the customers."));
    return () => {
      live = false;
    };
  }, [api]);

  const startSession = () => {
    if (!picked) return;
    setActiveCustomer(picked);
    void session.start(picked);
  };
  const customer = customers?.find((c) => c.customer_id === activeCustomer);

  return (
    <div className="app">
      <a className="skip-link" href="#inspector">
        Skip to the inspector
      </a>
      <header className="band">
        <h1>Support agent inspector</h1>
        <p className="band__note">Local demo. Customers and orders are synthetic.</p>
      </header>

      <main className="split">
        <section className="pane pane--chat" aria-label="Customer side">
          <div className="picker">
            <label htmlFor="customer" className="label">
              Synthetic customer
            </label>
            <select id="customer" className="field" value={picked} onChange={(e) => setPicked(e.target.value)} disabled={!customers}>
              {(customers ?? []).map((c) => (
                <option key={c.customer_id} value={c.customer_id}>
                  {c.customer_id} ({c.tier}, {c.order_ids.length} orders)
                </option>
              ))}
            </select>
            <button type="button" className="btn" onClick={startSession} disabled={!picked}>
              {activeCustomer ? "Start new session" : "Start session"}
            </button>
            <CustomerHint customers={customers} loadError={loadError} customer={customer} />
            {loadError && (
              <p className="notice notice--error" role="alert">
                {loadError} Check that the api is running, then reload this page.
              </p>
            )}
          </div>

          <div className="tabs" role="tablist" aria-label="Channel">
            <button
              type="button"
              role="tab"
              id="tab-web"
              aria-controls="panel-web"
              aria-selected={tab === "web"}
              tabIndex={tab === "web" ? 0 : -1}
              onKeyDown={onTabKey}
              onClick={() => setTab("web")}
            >
              Web chat
            </button>
            <button
              type="button"
              role="tab"
              id="tab-wa"
              aria-controls="panel-wa"
              aria-selected={tab === "whatsapp"}
              tabIndex={tab === "whatsapp" ? 0 : -1}
              onKeyDown={onTabKey}
              onClick={() => setTab("whatsapp")}
            >
              WhatsApp (simulated)
            </button>
          </div>

          <div role="tabpanel" id="panel-web" aria-labelledby="tab-web" hidden={tab !== "web"} className="tabpanel">
            <ChatPanel
              chat={session.chat}
              status={session.status}
              statusMessage={session.statusMessage}
              customerId={activeCustomer}
              onSend={session.send}
              onRestart={startSession}
            />
          </div>
          <div role="tabpanel" id="panel-wa" aria-labelledby="tab-wa" hidden={tab !== "whatsapp"} className="tabpanel">
            {picked ? (
              <WhatsAppSimulator key={picked} customerId={picked} simulate={api.simulateWhatsApp} />
            ) : (
              <p className="empty">Pick a synthetic customer first.</p>
            )}
          </div>
        </section>

        {/* Focusable: on a wide screen this pane scrolls on its own, and a keyboard user must be able to scroll it. */}
        <section id="inspector" className="pane pane--inspect" aria-label="Inspector" tabIndex={0}>
          <InspectorPanel chat={session.chat} />
        </section>
      </main>
    </div>
  );
}
