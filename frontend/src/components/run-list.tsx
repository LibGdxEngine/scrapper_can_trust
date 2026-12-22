import Link from "next/link";
import { AGENT_WORDS, tone } from "@/lib/goals";
import { ago, money } from "@/lib/text";
import type { AgentRunSummary, GoalRunSummary } from "@/lib/types";
import { Status } from "./feedback";
import styles from "./run-list.module.css";

type RunRow = {
  href: string;
  title: string;
  note: string;
  status: AgentRunSummary["status"] | GoalRunSummary["status"];
  words: string;
  cost: number;
  at: number;
};

export function goalRow(run: GoalRunSummary): RunRow {
  return {
    href: `/goals/run/?id=${run.id}`,
    title: run.title,
    note: `Run ${run.id}`,
    status: run.status,
    words: run.status_words.split(":")[0] ?? run.status_words,
    cost: run.cost_usd,
    at: run.created_at,
  };
}

export function agentRow(run: AgentRunSummary): RunRow {
  return {
    href: `/run/?id=${run.id}`,
    title: run.title,
    note: run.message,
    status: run.status,
    words: AGENT_WORDS[run.status] ?? run.status,
    cost: run.cost,
    at: run.created_at,
  };
}

export function RunList({ rows }: { rows: RunRow[] }) {
  return (
    <ul className={styles.list}>
      {rows.map((row) => (
        <li key={row.href}>
          <Link className={styles.row} href={row.href}>
            <span className={styles.what}>
              <strong>{row.title}</strong>
              <span className={styles.note} dir="auto">
                {row.note}
              </span>
            </span>
            <span className={styles.status}>
              <Status tone={tone(row.status)}>{row.words}</Status>
            </span>
            <span className={styles.facts}>
              {ago(row.at)}, {money(row.cost)}
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}
