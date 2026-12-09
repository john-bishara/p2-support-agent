import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiError, DEMO_OFF_MESSAGE } from "../lib/api";
import { WhatsAppSimulator } from "./WhatsAppSimulator";

const reply = { simulated: true as const, event_id: 3, status: "processed", reply: "Order A1 is shipped. [EMAIL]" };

describe("WhatsAppSimulator", () => {
  it("is visibly labelled as simulated", () => {
    render(<WhatsAppSimulator customerId="C001" simulate={vi.fn()} />);
    expect(screen.getByRole("heading", { name: /whatsapp.*simulated/i })).toBeInTheDocument();
  });

  it("sends a message through the simulate endpoint and shows the masked reply", async () => {
    const user = userEvent.setup();
    const simulate = vi.fn().mockResolvedValue(reply);
    render(<WhatsAppSimulator customerId="C001" simulate={simulate} />);
    await user.type(screen.getByRole("textbox", { name: /whatsapp message/i }), "where is A1?");
    await user.click(screen.getByRole("button", { name: /send/i }));
    expect(simulate).toHaveBeenCalledWith("C001", "where is A1?");
    expect(await screen.findByText("Order A1 is shipped. [EMAIL]")).toBeInTheDocument();
    expect(screen.queryByText("where is A1?")).toBeNull();
    expect(screen.getByText(/webhook event #3/i)).toBeInTheDocument();
  });

  it("says when the webhook could not process the message, and that the inspector shows web chat only", async () => {
    const user = userEvent.setup();
    const simulate = vi.fn().mockResolvedValue({ ...reply, status: "failed", reply: null });
    render(<WhatsAppSimulator customerId="C001" simulate={simulate} />);
    expect(screen.getByText(/inspector shows the web chat only/i)).toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: /whatsapp message/i }), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));
    expect(await screen.findByText(/status: failed/i)).toBeInTheDocument();
  });

  it("shows the server's problem in plain words", async () => {
    const user = userEvent.setup();
    const simulate = vi.fn().mockRejectedValue(new ApiError(DEMO_OFF_MESSAGE, 404));
    render(<WhatsAppSimulator customerId="C001" simulate={simulate} />);
    await user.type(screen.getByRole("textbox", { name: /whatsapp message/i }), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("P2V2_DEMO_LOGIN=1");
  });

  it("invites a first message while the log is empty, and says when the webhook is working", async () => {
    const user = userEvent.setup();
    let release: (v: typeof reply) => void = () => {};
    const simulate = vi.fn(() => new Promise<typeof reply>((r) => (release = r)));
    render(<WhatsAppSimulator customerId="C001" simulate={simulate} />);
    expect(screen.getByText(/no simulated messages yet/i)).toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: /whatsapp message/i }), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));
    expect(screen.queryByText(/no simulated messages yet/i)).toBeNull();
    expect(screen.getByText("Webhook is processing")).toBeInTheDocument();
    release(reply);
    expect(await screen.findByText(/webhook event #3/i)).toBeInTheDocument();
  });
});
