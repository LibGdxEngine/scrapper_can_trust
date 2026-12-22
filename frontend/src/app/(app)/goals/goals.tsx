"use client";

import Link from "next/link";
import { Loading } from "@/components/feedback";
import { goalRow, RunList } from "@/components/run-list";
import { useApi } from "@/lib/api";
import { chains } from "@/lib/goals";
import { shortDescription } from "@/lib/text";
import type { Goals } from "@/lib/types";
import styles from "./goals.module.css";

// A heading for the chains we know; a new first goal shows without one.
const HEADINGS: Record<string, string> = {
  find_leads: "Reach new customers",
  content_plan: "Post every month",
};

function Heading({ goal }: { goal: string }) {
  return HEADINGS[goal] ? <h2>{HEADINGS[goal]}</h2> : null;
}

export function GoalsPage() {
  const { data, error } = useApi<Goals>("/api/goals", { refreshInterval: 10_000 });
  if (!data) return <Loading error={error} />;

  return (
    <div className="stack loose">
      <header className="stack">
        <h1>Goals</h1>
        <p className="measure">
          A goal works until its checks pass or its budget is used. It asks you before it spends more and before anything would be
          sent or published. Sending is a dry run for now: nothing leaves this service.
        </p>
      </header>

      {chains(data.ready).map((chain) => (
        <section key={chain[0]?.key} className="stack">
          <Heading goal={chain[0]?.key ?? ""} />
          <ol className={styles.chain}>
            {chain.map((goal) => (
              <li key={goal.key}>
                <div className={styles.step}>
                  <h3>{goal.title}</h3>
                  <p className="muted">{shortDescription(goal.description)}</p>
                </div>
                <Link className="button plain" href={`/goals/start/?goal=${goal.key}`} aria-label={`Set up ${goal.title}`}>
                  Set up
                </Link>
              </li>
            ))}
          </ol>
        </section>
      ))}

      <section className="stack">
        <h2>Your goal runs</h2>
        {data.runs.length > 0 ? (
          <RunList rows={data.runs.map(goalRow)} />
        ) : (
          <p className="muted">No goal runs yet. “Find leads” and “Monthly content plan” are the places to start.</p>
        )}
      </section>

      {data.soon.length > 0 && (
        <section className="stack">
          <h2>Coming soon</h2>
          <ul className={styles.soon}>
            {data.soon.map((goal) => (
              <li key={goal.key}>
                <h3>{goal.title}</h3>
                <p className="muted small">{shortDescription(goal.description)}</p>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
