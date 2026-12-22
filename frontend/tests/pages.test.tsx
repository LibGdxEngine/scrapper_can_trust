import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { mutate, SWRConfig } from "swr";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApprovalCard } from "@/app/(app)/goals/run/approval";
import { GoalRunView } from "@/app/(app)/goals/run/goal-run";
import { StartForm } from "@/app/(app)/goals/start/start";
import { LeadRow } from "@/app/(app)/leads/leads";
import { Home } from "@/app/(app)/home";
import { Form, ProfilePage } from "@/app/(app)/profile/profile";
import { AgentRunView } from "@/app/(app)/run/agent-run";
import { Report } from "@/components/report";
import { Shell } from "@/components/shell";
import { SESSION } from "@/lib/api";
import type { AgentRun, Approval, FieldKind, FormField, GoalForm, GoalRun, Leads } from "@/lib/types";
import { router } from "./setup";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const button = (name: string | RegExp) => screen.queryByRole("button", { name });
const answer = (status: number, body: unknown) => vi.fn(async () => new Response(JSON.stringify(body), { status }));
const posted = (fetched: ReturnType<typeof answer>) =>
  JSON.parse((fetched.mock.calls[0] as unknown as [string, RequestInit])[1].body as string) as Record<string, unknown>;

const approval: Approval = {
  id: 4,
  kind: "send",
  status: "pending",
  question: "Send 2 messages? This is a dry run.",
  summary: "",
  items: [
    { key: "a#email", channel: "email", payload: { to: "a@x.example", body: "مرحبا بكم في متجرنا\nاتصل 123" }, text: "" },
    { key: "b#email", channel: "email", payload: {}, text: "Plain text" },
  ],
  details: { dry_run: true },
  decision: null,
};

const run: GoalRun = {
  id: 12,
  goal: "first_contact",
  title: "First-contact messages",
  status: "done",
  status_words: "Done",
  reason: "",
  reason_words: "",
  error: "",
  note: "",
  executing: false,
  created_at: 0,
  cost_usd: 0.5,
  budget_usd: 2,
  steps: 3,
  max_steps: 10,
  pending: [],
  answered: [],
  columns: ["company", "source_url", "website"],
  records: [
    { key: "k1", status: "new", data: { company: "مقهى النيل 24", source_url: "https://a.example/x", website: "javascript:alert(1)" } },
  ],
  unmet: [],
  downloads: ["output.csv"],
  dry_runs: ["approval-4.json"],
  delivery: [],
  log: [],
  can_resume: false,
  can_stop: false,
  can_redeliver: false,
  lang: "ar",
  dir: "rtl",
};

/** A server in memory: what each GET address answers now, and every POST it got. */
function server(answers: Record<string, unknown>) {
  const posts: { path: string; token: string | null; body: unknown }[] = [];
  const fetched = vi.fn(async (path: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posts.push({ path, token: new Headers(init.headers).get("x-csrf-token"), body: JSON.parse(init.body as string) });
      return new Response('{"ok": true}');
    }
    return new Response(JSON.stringify(answers[path] ?? { detail: "No such address." }), { status: path in answers ? 200 : 404 });
  });
  vi.stubGlobal("fetch", fetched);
  return { answers, posts };
}

const session = (email: string, csrf: string) => ({ user: { email }, csrf, runs_left: 5, runs_per_day: 5, needs_code: false });
const Fresh = ({ children }: { children: ReactNode }) => (
  <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>{children}</SWRConfig>
);

describe("an approval", () => {
  it("approves everything while all is ticked, and the ticked items otherwise", async () => {
    const onAnswer = vi.fn(async () => undefined);
    render(<ApprovalCard approval={approval} lang="ar" dir="rtl" onAnswer={onAnswer} />);
    await userEvent.click(screen.getByRole("button", { name: "Approve all 2" }));
    expect(onAnswer).toHaveBeenLastCalledWith({ action: "approve", items: [] });
    await userEvent.click(screen.getByRole("checkbox", { name: "a#email" }));
    await userEvent.click(screen.getByRole("button", { name: "Approve 1 of 2" }));
    expect(onAnswer).toHaveBeenLastCalledWith({ action: "approve_selected", items: ["b#email"] });
    await userEvent.click(screen.getByRole("checkbox", { name: "b#email" }));
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Approve 0 of 2" }).disabled).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Reject all" }));
    expect(onAnswer).toHaveBeenLastCalledWith({ action: "reject", items: [] });
  });

  it("does not say all of a single item, and approves nothing once it is unticked", async () => {
    const onAnswer = vi.fn(async () => undefined);
    render(<ApprovalCard approval={{ ...approval, items: approval.items.slice(0, 1) }} lang="ar" dir="rtl" onAnswer={onAnswer} />);
    expect(button("Reject")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(onAnswer).toHaveBeenLastCalledWith({ action: "approve", items: [] });
    await userEvent.click(screen.getByRole("checkbox"));
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Approve" }).disabled).toBe(true);
  });

  it("shows what would go out, in the owner's language and direction", () => {
    const { container } = render(<ApprovalCard approval={approval} lang="ar" dir="rtl" onAnswer={vi.fn()} />);
    expect(container.querySelector('div[lang="ar"][dir="rtl"]')?.textContent).toContain("مرحبا بكم");
    expect(screen.getByText("a@x.example").closest("bdi")?.dir).toBe("ltr");
    expect(screen.getByText("Plain text")).toBeTruthy();
  });

  it("shows the facts of a question without items", () => {
    render(
      <ApprovalCard
        approval={{ ...approval, question: "Continue?", items: [], details: { new_budget_usd: 3 } }}
        lang="en"
        dir="ltr"
        onAnswer={vi.fn()}
      />,
    );
    expect(screen.getByText("New budget usd")).toBeTruthy();
    expect(button("Approve")).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });
});

describe("a goal run", () => {
  it("offers only the actions the server allows", async () => {
    const act = vi.fn(async () => undefined);
    const { rerender } = render(<GoalRunView run={run} act={act} />);
    for (const name of ["Resume", "Stop", /Ask me again/]) expect(button(name)).toBeNull();
    rerender(<GoalRunView run={{ ...run, can_resume: true, can_stop: true, can_redeliver: true }} act={act} />);
    await userEvent.click(screen.getByRole("button", { name: "Resume" }));
    expect(act).toHaveBeenLastCalledWith("resume");
    await userEvent.click(screen.getByRole("button", { name: /Ask me again/ }));
    expect(act).toHaveBeenLastCalledWith("redeliver");
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(act).toHaveBeenCalledTimes(2); // asks once more first
    await userEvent.click(screen.getByRole("button", { name: "Stop the run" }));
    expect(act).toHaveBeenLastCalledWith("stop");
  });

  it("keeps a record's key in one piece in a right-to-left list", () => {
    const key = "2027-01-01-instagram-topic-fa4480";
    render(<GoalRunView run={{ ...run, records: [{ key, status: "new", data: { channel: "whatsapp" } }] }} act={vi.fn()} />);
    const shown = screen.getAllByText(key);
    expect(shown).toHaveLength(2); // the headline and the field
    for (const element of shown) expect([element.tagName, element.dir]).toEqual(["BDI", "ltr"]);
    expect(screen.queryByText("whatsapp")).toBeNull();
  });

  it("lists records right to left, links only web addresses, and offers the files", () => {
    const { container } = render(<GoalRunView run={run} act={vi.fn()} />);
    const list = container.querySelector('ul[lang="ar"][dir="rtl"]') as HTMLElement;
    expect([...list.querySelectorAll("a")].map((link) => link.getAttribute("href"))).toEqual(["https://a.example/x"]);
    expect(list.querySelector("a")?.rel).toBe("noopener noreferrer nofollow");
    expect(list.textContent).toContain("javascript:alert(1)"); // shown as text, not linked
    expect(within(list).getAllByText("24")[0]?.dir).toBe("ltr");
    expect(screen.getByRole("link", { name: "CSV" }).getAttribute("href")).toBe("/api/goal-runs/12/files/output.csv");
    expect(screen.getByRole("link", { name: "approval-4.json" }).getAttribute("href")).toBe(
      "/api/goal-runs/12/outbox/approval-4.json",
    );
  });
});

describe("the start form", () => {
  const field = (name: string, kind: FieldKind, more: Partial<FormField> = {}): FormField => ({
    name,
    title: name,
    description: "",
    kind,
    required: false,
    minimum: null,
    maximum: null,
    max_length: null,
    choices: [],
    ...more,
  });
  const form: GoalForm = {
    key: "find_leads",
    title: "Find leads",
    description: "Finds leads.",
    ready: true,
    runs_left: 3,
    fields: [
      field("industry", "text", { required: true }),
      field("notes", "textarea", { max_length: 1000 }),
      field("day", "date"),
      field("count", "integer", { minimum: 1, maximum: 50 }),
      field("share", "number"),
      field("deliver", "checkbox"),
      field("mood", "select", { choices: ["warm", "dry"] }),
      field("channels", "multi", { choices: ["x", "linkedin"] }),
      field("keys", "list"),
    ],
    values: { industry: "", notes: "", day: "", count: "10", share: "", deliver: false, mood: "warm", channels: [], keys: [] },
  };

  it("draws every kind of field and posts what was given", async () => {
    const fetched = answer(200, { id: 9 });
    vi.stubGlobal("fetch", fetched);
    render(<StartForm form={form} />);
    await userEvent.type(screen.getByLabelText(/industry/), "مطاعم");
    const count = screen.getByLabelText<HTMLInputElement>("count");
    expect([count.type, count.min, count.max, count.step]).toEqual(["number", "1", "50", "1"]);
    expect(screen.getByLabelText("notes").tagName).toBe("TEXTAREA");
    expect(screen.getByLabelText<HTMLInputElement>("day").type).toBe("date");
    await userEvent.click(screen.getByLabelText("deliver"));
    await userEvent.selectOptions(screen.getByLabelText("mood"), "dry");
    await userEvent.click(screen.getByLabelText("LinkedIn"));
    await userEvent.click(screen.getByLabelText("X"));
    await userEvent.type(screen.getByLabelText("keys"), "a{enter}b");
    await userEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(posted(fetched).inputs).toEqual({
      ...form.values,
      industry: "مطاعم",
      deliver: true,
      mood: "dry",
      channels: ["x", "linkedin"],
      keys: "a\nb",
    });
    expect(router.push).toHaveBeenCalledWith("/goals/run/?id=9");
  });

  it("keeps what was typed after a refusal, and links to what solves it", async () => {
    vi.stubGlobal("fetch", answer(409, { detail: "Unfinished run.", existing: 7, needs_profile: true }));
    render(<StartForm form={form} />);
    await userEvent.type(screen.getByLabelText(/industry/), "cafes");
    await userEvent.click(screen.getByRole("button", { name: "Start" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Unfinished run.");
    expect(screen.getByRole("link", { name: "Open run 7" }).getAttribute("href")).toContain("/goals/run");
    expect(screen.getByRole("link", { name: /business answers/ }).getAttribute("href")).toContain("/profile");
    expect(screen.getByLabelText<HTMLInputElement>(/industry/).value).toBe("cafes");
    expect(router.push).not.toHaveBeenCalled();
  });

  it("cannot start a goal that is coming soon", () => {
    render(<StartForm form={{ ...form, ready: false, fields: [] }} />);
    expect(button("Start")).toBeNull();
    expect(screen.getByText(/cannot be started yet/)).toBeTruthy();
  });
});

describe("the business answers", () => {
  const question = { section: "Offer", example: "", required: false, when: null };

  it("asks a conditional question only when it applies, and saves", async () => {
    const fetched = answer(200, { ok: true });
    vi.stubGlobal("fetch", fetched);
    render(
      <Form
        form={{
          questions: [
            { ...question, key: "model", text: "Model", required: true },
            { ...question, key: "decider", text: "Who decides", required: true, when: { key: "model", words: ["b2b"] } },
          ],
          answers: { model: "" },
          missing: ["Voice and tone"],
        }}
      />,
    );
    expect(screen.getByText("Goals also need: Voice and tone.")).toBeTruthy();
    expect(screen.queryByLabelText(/Who decides/)).toBeNull();
    await userEvent.type(screen.getByLabelText(/Model/), "B2B");
    await userEvent.type(screen.getByLabelText(/Who decides/), "the owner");
    await userEvent.click(screen.getByRole("button", { name: "Save answers" }));
    expect(posted(fetched)).toEqual({ answers: { model: "B2B", decider: "the owner" } });
  });
});

describe("the business page", () => {
  it("starts from the stored answers each time it is opened", async () => {
    const question = { key: "sell", section: "Offer", text: "What you sell", example: "", required: true, when: null };
    const overview = { has_profile: false, agents: [], runs: [], files: [] };
    const { answers, posts } = server({
      "/api/profile": { questions: [question], answers: { sell: "" }, missing: [] },
      "/api/overview": overview,
      "/api/goals": { ready: [], soon: [], runs: [] },
      [SESSION]: session("a@x.example", "token-a"),
    });
    const home = render(<Home />);
    await screen.findByRole("link", { name: "Answer the questions" });
    home.unmount();
    const first = render(<ProfilePage />);
    await userEvent.type(await screen.findByLabelText(/What you sell/), "coffee");
    await userEvent.click(screen.getByRole("button", { name: "Save answers" }));
    expect(posts[0]?.body).toEqual({ answers: { sell: "coffee" } });
    answers["/api/profile"] = { questions: [question], answers: { sell: "coffee" }, missing: [] };
    answers["/api/overview"] = { ...overview, has_profile: true };
    first.unmount();
    const again = render(<Home />); // knows of the answers at once, not at its next refresh
    expect(await screen.findByLabelText("What should we work on?")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Answer the questions" })).toBeNull();
    again.unmount();
    render(<ProfilePage />);
    expect((await screen.findByLabelText<HTMLInputElement>(/What you sell/)).value).toBe("coffee");
  });
});

describe("the frame", () => {
  it("takes an account's page away when another account logs in in another tab", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined); // jsdom cannot reload a page
    const { answers } = server({ [SESSION]: session("a@x.example", "token-a") });
    render(
      <Shell>
        <input aria-label="typed by A" />
      </Shell>,
    );
    expect(await screen.findByLabelText("typed by A")).toBeTruthy();
    await act(() => mutate(SESSION)); // the same account: nothing changes
    expect(screen.getByLabelText("typed by A")).toBeTruthy();
    answers[SESSION] = session("b@x.example", "token-b");
    await act(() => mutate(SESSION));
    await waitFor(() => expect(screen.queryByLabelText("typed by A")).toBeNull());
  });
});

describe("home", () => {
  it("asks a new account about its business, and still lets it start a run", async () => {
    const overview = { has_profile: false, agents: [{ key: "research", title: "Market research" }], runs: [], files: [] };
    const { answers, posts } = server({
      "/api/overview": overview,
      "/api/goals": { ready: [], soon: [], runs: [] },
      [SESSION]: session("a@x.example", "token-a"),
    });
    const { unmount } = render(<Home />, { wrapper: Fresh });
    expect((await screen.findByRole("link", { name: "Answer the questions" })).getAttribute("href")).toContain("/profile");
    await userEvent.type(screen.getByLabelText("What should we work on?"), "Who?");
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: "Start" }).disabled).toBe(false));
    await userEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(posts).toEqual([{ path: "/api/runs", token: "token-a", body: { agent: "research", message: "Who?" } }]);
    unmount();
    answers["/api/overview"] = { ...overview, has_profile: true };
    render(<Home />, { wrapper: Fresh });
    expect(await screen.findByLabelText("What should we work on?")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Answer the questions" })).toBeNull();
  });
});

describe("a lead", () => {
  const book: Leads = { leads: [], statuses: ["contacted", "replied", "do_not_contact"], lang: "ar", dir: "rtl" };
  const lead = {
    key: "nil.example",
    company: "مقهى النيل",
    status: "new",
    region: "",
    contacts: ["email_generic: info@nil.example"],
    source_url: "javascript:alert(1)",
  };

  it("saves a status by its button, not while choosing, and is deleted only after a second yes", async () => {
    const change = vi.fn(async () => undefined);
    render(<LeadRow lead={lead} book={book} change={change} />);
    expect(button("Save status")).toBeNull();
    await userEvent.selectOptions(screen.getByRole("combobox"), "do_not_contact");
    expect(change).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Save status" }));
    expect(document.activeElement).toBe(screen.getByRole("combobox"));
    expect(change).toHaveBeenLastCalledWith("status", { key: "nil.example", status: "do_not_contact" });
    await userEvent.click(screen.getByRole("button", { name: "Delete مقهى النيل" }));
    expect(change).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/cannot be undone/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Delete the lead" }));
    expect(change).toHaveBeenLastCalledWith("delete", { key: "nil.example" });
  });

  it("does not link an address that is not on the web", () => {
    render(<LeadRow lead={lead} book={book} change={vi.fn()} />);
    expect(screen.queryByRole("link")).toBeNull();
  });
});

describe("an agent run", () => {
  const agentRun: AgentRun = {
    id: 3,
    agent: "research",
    title: "Market research",
    message: "Who?",
    status: "waiting",
    created_at: 0,
    cost: 0,
    log: ["one"],
    question: "Which country?",
    reply: "",
    error: "",
    files: [],
    can_stop: true,
    can_retry: false,
  };

  it("sends the answer to the agent's question", async () => {
    const act = vi.fn(async () => undefined);
    render(<AgentRunView run={agentRun} act={act} />);
    await userEvent.type(screen.getByLabelText("Which country?"), "Egypt");
    await userEvent.click(screen.getByRole("button", { name: "Send answer" }));
    expect(act).toHaveBeenCalledWith("answer", { answer: "Egypt" });
  });

  it("offers a retry only when the server allows one", () => {
    const failed: AgentRun = { ...agentRun, status: "failed", question: null, error: "It failed.", can_stop: false };
    const { rerender } = render(<AgentRunView run={failed} act={vi.fn()} />);
    expect(button(/Retry/)).toBeNull();
    expect(button("Stop")).toBeNull();
    rerender(<AgentRunView run={{ ...failed, can_retry: true }} act={vi.fn()} />);
    expect(button(/Retry/)).toBeTruthy();
  });

  it("follows the log when it no longer grows, unless the reader has scrolled up", () => {
    let height = 500; // jsdom has no layout
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(() => height);
    const { rerender } = render(<AgentRunView run={{ ...agentRun, log: ["one", "two"] }} act={vi.fn()} />);
    const box = screen.getByLabelText("Progress log");
    expect(box.scrollTop).toBe(500);
    height = 600;
    rerender(<AgentRunView run={{ ...agentRun, log: ["two", "three, a longer line"] }} act={vi.fn()} />);
    expect(box.scrollTop).toBe(600);
    fireEvent.scroll(box, { target: { scrollTop: 100 } });
    height = 700;
    rerender(<AgentRunView run={{ ...agentRun, log: ["three, a longer line", "four"] }} act={vi.fn()} />);
    expect(box.scrollTop).toBe(100);
    vi.restoreAllMocks();
  });
});

describe("a report", () => {
  it("renders Markdown without raw HTML, remote images or unsafe links", () => {
    const { container } = render(
      <Report
        text={
          "# Title\n\n**bold** [good](https://a.example) [bad](javascript:alert(1)) ![pixel](https://e.example/p.png)\n\n<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>\n\n| a |\n|---|\n| 1 |"
        }
      />,
    );
    expect(container.querySelector("script, img, iframe")).toBeNull();
    expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(["https://a.example"]);
    expect(screen.getByText("pixel")).toBeTruthy();
    expect(container.textContent).toContain("<script>alert(1)</script>"); // as text: nothing a draft says is dropped
    expect(screen.getByRole("heading", { name: "Title" }).dir).toBe("auto");
    expect(container.querySelector("table")).toBeTruthy();
  });
});
