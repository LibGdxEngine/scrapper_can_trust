import { humanise, money } from "./text";
import type { AgentStatus, Approval, GoalInfo, GoalRecord, GoalRun, GoalStatus, When } from "./types";

/** Goals in working order: each one that starts from nothing, followed by those that use its results. */
export function chains(goals: GoalInfo[]): GoalInfo[][] {
  const keys = new Set(goals.map((goal) => goal.key));
  const isFirst = (goal: GoalInfo) => !goal.requires || !keys.has(goal.requires);
  const after = (goal: GoalInfo): GoalInfo[] =>
    goals.filter((next) => next.requires === goal.key).flatMap((next) => [next, ...after(next)]);
  return goals.filter(isFirst).map((goal) => [goal, ...after(goal)]);
}

export type Tone = "you" | "working" | "good" | "partial" | "bad" | "quiet";

const TONES: Record<AgentStatus | GoalStatus, Tone> = {
  waiting: "you",
  waiting_approval: "you",
  interrupted: "you",
  queued: "working",
  running: "working",
  done: "good",
  not_done: "partial",
  failed: "bad",
  stopped: "quiet",
  stale: "quiet",
};

/** "you" is the one tone that gets the highlighter: the run cannot go on without its owner. */
export function tone(status: AgentStatus | GoalStatus): Tone {
  return TONES[status] ?? "quiet";
}

export const AGENT_WORDS: Record<AgentStatus, string> = {
  queued: "Waiting to start",
  running: "Working",
  waiting: "Waiting for your answer",
  done: "Done",
  failed: "Failed",
  stopped: "Stopped",
};

/** The same rule as marketing/core/intake.py `When`: words = "mentions one of", none = "not no". */
export function applies(when: When | null, answers: Record<string, string>): boolean {
  if (!when) return true;
  const answer = (answers[when.key] ?? "").trim().toLowerCase();
  if (when.words.length > 0) return when.words.some((word) => answer.includes(word));
  return !["", "no", "n", "none"].includes(answer);
}

const HEADLINES = ["company", "topic", "title", "subject"];
const PREVIEWS = ["body", "copy_text", "hook", "why_fit"];
const FACTS = ["date", "step", "channel", "format", "region", "category"];

const textOf = (record: GoalRecord, names: string[]): [string, string] => {
  for (const name of names) {
    const value = record.data[name];
    if (typeof value === "string" && value.trim()) return [name, value];
  }
  return ["", ""];
};

/** The closed row of a record: what names it, a line of its text, and its short facts. */
export function digest(record: GoalRecord): { headline: string; preview: string; facts: string[] } {
  const [, headline] = textOf(record, HEADLINES);
  const [, preview] = textOf(record, PREVIEWS);
  const facts = FACTS.map((name) => {
    const value = record.data[name];
    if (value === undefined || value === null || value === "") return "";
    return name === "step" ? `step ${String(value)}` : String(value);
  }).filter(Boolean);
  return { headline: headline || record.key, preview, facts };
}

/** A field as shown: a channel by its name, everything else as stored. */
export function shown(name: string, value: unknown): unknown {
  return ["channel", "format"].includes(name) && typeof value === "string" ? humanise(value) : value;
}

/** What Resume does next. Delivering approved items makes no model call, so it costs nothing. */
export function resumeText(run: GoalRun): string {
  const latest = run.answered.reduce<Approval | null>((last, one) => (last && last.id > one.id ? last : one), null);
  if (run.status === "waiting_approval" && latest && ["send", "publish"].includes(latest.kind)) {
    return "Resume writes what you approved to the dry-run file and finishes the run. This costs nothing.";
  }
  return `It goes on from what it has saved, and may use up to ${money(Math.max(0, run.budget_usd - run.cost_usd))} more of its budget.`;
}

/** What to post for an approval, from the ticked items. Null when nothing is ticked. */
export function approvalBody(all: string[], ticked: ReadonlySet<string>): { action: string; items: string[] } | null {
  const items = all.filter((key) => ticked.has(key));
  if (all.length > 0 && items.length === 0) return null;
  return items.length === all.length ? { action: "approve", items: [] } : { action: "approve_selected", items };
}
