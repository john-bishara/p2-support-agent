import { useEffect, useState } from "react";
import { ChatPanel } from "./chat/ChatPanel";
import { useChatSession, type SessionDeps } from "./chat/useChatSession";
import { WhatsAppSimulator } from "./chat/WhatsAppSimulator";
import { InspectorPanel } from "./inspector/InspectorPanel";
import type { DemoCustomer } from "./lib/api";

type Tab = "web" | "whatsapp";

export function App(deps: SessionDeps) {
  const { api } = deps;
  const [customers, setCustomers] = useState<DemoCustomer[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [picked, setPicked] = useState("");
  const [activeCustomer, setActiveCustomer] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("web");
  const session = useChatSession(deps);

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
      <header className="topbar">
        <h1>Support agent inspector</h1>
        <p className="topbar__note">Local demo. Customers and orders are synthetic.</p>
      </header>

      <main className="split">
        <section className="pane pane--chat" aria-label="Customer side">
          <div className="picker">
            <label htmlFor="customer">Synthetic customer</label>
            <select id="customer" value={picked} onChange={(e) => setPicked(e.target.value)} disabled={!customers}>
              {(customers ?? []).map((c) => (
                <option key={c.customer_id} value={c.customer_id}>
                  {c.customer_id} ({c.tier}, {c.order_ids.length} orders)
                </option>
              ))}
            </select>
            <button type="button" className="btn" onClick={startSession} disabled={!picked}>
              {activeCustomer ? "Start new session" : "Start session"}
            </button>
            <p className="picker__hint">
              {customers ? `${customers.length} synthetic customers (simulated data).` : loadError ? "" : "Loading synthetic customers…"}
              {customer && customer.order_ids.length > 0 && (
                <>
                  {" "}
                  Orders of {customer.customer_id}: <code>{customer.order_ids.join(", ")}</code>
                </>
              )}
            </p>
            {loadError && (
              <p className="notice notice--error" role="alert">
                {loadError}
              </p>
            )}
          </div>

          <div className="tabs" role="tablist" aria-label="Channel">
            <button type="button" role="tab" id="tab-web" aria-controls="panel-web" aria-selected={tab === "web"} onClick={() => setTab("web")}>
              Web chat
            </button>
            <button type="button" role="tab" id="tab-wa" aria-controls="panel-wa" aria-selected={tab === "whatsapp"} onClick={() => setTab("whatsapp")}>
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
              <p className="muted">Pick a synthetic customer first.</p>
            )}
          </div>
        </section>

        <section className="pane pane--inspect" aria-label="Inspector">
          <InspectorPanel chat={session.chat} />
        </section>
      </main>
    </div>
  );
}
