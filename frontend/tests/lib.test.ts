import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, read, send, SESSION } from "@/lib/api";
import { applies, approvalBody, chains, digest, resumeText, shown, tone } from "@/lib/goals";
import type { Approval, GoalRun } from "@/lib/types";
import { ago, cell, checkText, contactParts, humanise, isWebUrl, shortDescription, siteOf, splitQuestion, tokens } from "@/lib/text";

const ltr = (text: string) => tokens(text).filter((token) => token.ltr).map((token) => token.text);

describe("text", () => {
  it("isolates addresses and numbers inside Arabic text and loses no character", () => {
    const text = "اتصل <b>بنا</b> على info@x.example أو +20 100 000 0000 https://x.example/a?b=1";
    expect(ltr(text)).toEqual(["b", "b", "info@x.example", "+20 100 000 0000", "https://x.example/a?b=1"]);
    expect(tokens(text).map((token) => token.text).join("")).toBe(text);
    expect(tokens("")).toEqual([]);
  });

  it("keeps a key, a domain or a path in one piece, so right-to-left text cannot turn its parts round", () => {
    const names = [
      "2027-01-01-instagram-topic-fa4480",
      "littlestars.example#whatsapp#step-2",
      "facebook.com/cafe_nil-2#email",
      "goals/post_copy/12/images/a1b2.png",
      "facebook.com/profile.php?id=123",
    ];
    for (const name of names) {
      expect(tokens(name)).toEqual([{ text: name, ltr: true }]);
      expect(ltr(`المنشور ${name} جاهز`)).toEqual([name]);
    }
  });

  it("never sets apart a part of a name: the parts would change places", () => {
    for (const name of ["Al-Nour Cafe", "El-Abd Patisserie, Cairo", "7-Eleven Cairo", "Studio 54", "Café Zoë 2"]) {
      expect(tokens(name)).toEqual([{ text: name, ltr: true }]);
      expect(ltr(`مرحبا ${name}، نحن هنا`)).toEqual([name]);
    }
    expect(tokens("Fresh coffee, weekly. Or not?")).toEqual([{ text: "Fresh coffee, weekly. Or not?", ltr: true }]);
    expect(ltr("في 2027-01-01 الساعة 10")).toEqual(["2027-01-01", "10"]);
    expect(ltr("خصم 10 7-Eleven و 5 Instagram")).toEqual(["10", "7-Eleven", "5", "Instagram"]);
    expect(ltr("زوروا https://x.example/قهوة اليوم")).toEqual(["https://x.example/قهوة"]);
    expect(tokens("...")).toEqual([{ text: "...", ltr: false }]);
  });

  it("leaves a phrase with brackets to the browser, which keeps the pair together", () => {
    for (const text of [
      "نقدم Latte (50 جنيه) اليوم",
      "نقدم Cold Brew (250 مل) اليوم",
      "فريق Al-Nour Cafe (Zamalek) نحن هنا",
      "عرض Black Friday [UNVERIFIED] قريبا",
      "شكرا Thanks :) Acme نحن",
    ]) {
      expect(ltr(text)).toEqual([]);
      expect(tokens(text).map((token) => token.text).join("")).toBe(text);
    }
    expect(ltr("فرع 7-Eleven Cairo (Zamalek) هنا")).toEqual(["7-Eleven Cairo"]);
    expect(ltr("اتصل (+20 100 000 0000) الآن")).toEqual(["+20 100 000 0000"]);
    expect(ltr("اتصل (02) 2735 1234 أو (+20)100 000 0000 الآن")).toEqual(["(02) 2735 1234", "(+20)100 000 0000"]);
    expect(ltr("العرض (50) جنيه")).toEqual(["50"]);
  });

  it("reads long text in one go, whatever is in it", () => {
    const started = performance.now();
    for (const part of ["a", ".", "a.", "1 ", "-", "https://", "a@", "(", "a(", "[a", "()"]) tokens(`ا a${part.repeat(20_000)} ا`);
    expect(performance.now() - started).toBeLessThan(2000);
  });

  it("names a site without the newest browser functions", () => {
    vi.stubGlobal("URL", class extends URL { static parse = undefined as never; });
    expect(siteOf("https://www.a.example/x?y=1")).toBe("www.a.example");
    expect(siteOf("http://[")).toBe("http://[");
    vi.unstubAllGlobals();
  });

  it("writes every kind of value as text", () => {
    expect(cell(null)).toBe("");
    expect(cell(true)).toBe("yes");
    expect(cell(0)).toBe("0");
    expect(cell(["a", { type: "email", value: "x" }])).toBe("a; type: email, value: x");
  });

  it("links http(s) addresses only", () => {
    expect(isWebUrl("https://a.example")).toBe(true);
    expect(isWebUrl("HTTP://a.example")).toBe(true);
    for (const value of ["javascript:alert(1)", " https://a.example", "data:text/html,x", "/x", 3, null]) {
      expect(isWebUrl(value)).toBe(false);
    }
  });

  it("turns stored names into words", () => {
    expect(humanise("why_fit")).toBe("Why fit");
    expect(humanise("linkedin")).toBe("LinkedIn");
    expect(contactParts("email_generic: a: b@x.example")).toEqual(["Email", "a: b@x.example"]);
    expect(contactParts("plain")).toEqual(["", "plain"]);
    expect(checkText("MinItemsForMonth: 0 record(s)")).toBe("Min items for month: 0 record(s)");
    expect(checkText("LanguageMatches[body]: x")).toBe("Language matches[body]: x");
  });

  it("shortens a description and splits a question", () => {
    expect(shortDescription("Plans a month: pillars. More.")).toBe("Plans a month.");
    expect(shortDescription("No end")).toBe("No end");
    expect(splitQuestion("Send 2? This is a dry run.")).toEqual(["Send 2?", "This is a dry run."]);
    expect(splitQuestion("Continue with $3.00?")).toEqual(["Continue with $3.00?", ""]);
  });

  it("says how long ago", () => {
    const now = 1_800_000_000_000;
    expect(ago(now / 1000, now)).toBe("just now");
    expect(ago(now / 1000 - 300, now)).toBe("5 min ago");
    expect(ago(now / 1000 - 7200, now)).toBe("2 h ago");
  });
});

describe("goals", () => {
  const goal = (key: string, requires: string | null = null) => ({ key, title: key, description: "", requires });

  it("puts each goal after the one whose results it uses, and keeps every goal", () => {
    const found = chains([goal("plan"), goal("message", "leads"), goal("leads"), goal("post", "plan"), goal("orphan", "gone")]);
    expect(found.map((chain) => chain.map(({ key }) => key))).toEqual([["plan", "post"], ["leads", "message"], ["orphan"]]);
  });

  it("highlights only the states that wait for the owner", () => {
    const yours = (["waiting", "waiting_approval", "interrupted"] as const).map(tone);
    expect(new Set(yours)).toEqual(new Set(["you"]));
    const others = (["queued", "running", "done", "not_done", "failed", "stopped", "stale"] as const).map(tone);
    expect(others).not.toContain("you");
  });

  it("shows a conditional question by the intake's rule", () => {
    const words = { key: "model", words: ["b2b", "local"] };
    expect(applies(words, { model: "We are B2B" })).toBe(true);
    expect(applies(words, { model: "B2C" })).toBe(false);
    const any = { key: "regulated", words: [] };
    expect(applies(any, { regulated: "food" })).toBe(true);
    for (const answer of ["", " No ", "none", "n"]) expect(applies(any, { regulated: answer })).toBe(false);
    expect(applies(any, {})).toBe(false);
    expect(applies(null, {})).toBe(true);
  });

  it("never turns a partial choice into a full approval", () => {
    expect(approvalBody(["a", "b"], new Set(["a", "b"]))).toEqual({ action: "approve", items: [] });
    expect(approvalBody(["a", "b"], new Set(["b"]))).toEqual({ action: "approve_selected", items: ["b"] });
    expect(approvalBody(["a", "b"], new Set())).toBeNull();
    expect(approvalBody([], new Set())).toEqual({ action: "approve", items: [] });
  });

  it("says that delivering costs nothing, and what continuing the work may cost", () => {
    const answered = (kind: string, id = 1) => ({ id, kind }) as Approval;
    const run = { status: "waiting_approval", budget_usd: 2, cost_usd: 0.5 } as GoalRun;
    expect(resumeText({ ...run, answered: [answered("budget"), answered("send", 2)] })).toContain("costs nothing");
    expect(resumeText({ ...run, answered: [answered("budget", 3), answered("send", 2)] })).toContain("$1.50");
    expect(resumeText({ ...run, status: "interrupted", answered: [answered("send")] })).toContain("$1.50");
  });

  it("shows a channel by its name and leaves other fields alone", () => {
    expect(shown("channel", "whatsapp")).toBe("WhatsApp");
    expect(shown("body", "whatsapp")).toBe("whatsapp");
  });

  it("names a record by its best field, or its key", () => {
    const row = digest({ key: "k", status: "new", data: { company: "Café Nil", why_fit: "Fits", region: "Cairo", step: 2 } });
    expect(row).toEqual({ headline: "Café Nil", preview: "Fits", facts: ["step 2", "Cairo"] });
    expect(digest({ key: "k", status: "new", data: {} }).headline).toBe("k");
  });
});

describe("api", () => {
  afterEach(() => vi.unstubAllGlobals());
  const answer = (status: number, body: unknown) => vi.fn(async () => new Response(JSON.stringify(body), { status }));

  it("sends the session's token with every change", async () => {
    vi.stubGlobal("fetch", answer(200, { user: null, csrf: "token-1" }));
    await read(SESSION);
    const fetched = answer(200, { ok: true });
    vi.stubGlobal("fetch", fetched);
    await send("/api/logout");
    const [, init] = fetched.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.method).toBe("POST");
    expect(new Headers(init.headers).get("x-csrf-token")).toBe("token-1");
  });

  it("carries the server's sentence, status and extra facts", async () => {
    vi.stubGlobal("fetch", answer(409, { detail: "You already have a run.", existing: 7 }));
    const error = await send("/api/goals/x").catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ message: "You already have a run.", status: 409, body: { existing: 7 } });
  });

  it("explains an unreachable server and an answer that is not JSON", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("x"))));
    await expect(read("/api/leads")).rejects.toMatchObject({ status: 0, message: expect.stringContaining("cannot be reached") });
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>", { status: 502 })));
    await expect(read("/api/leads")).rejects.toMatchObject({ status: 502, message: expect.stringContaining("502") });
  });
});
