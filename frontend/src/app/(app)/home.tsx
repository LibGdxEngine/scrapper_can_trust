"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState, type FormEvent } from "react";
import { Loading, Refusal } from "@/components/feedback";
import { agentRow, goalRow, RunList } from "@/components/run-list";
import { send, SESSION, useAction, useApi } from "@/lib/api";
import { tone } from "@/lib/goals";
import type { Goals, Overview, Session } from "@/lib/types";
import styles from "./home.module.css";

const EXAMPLES: Record<string, string> = {
  research: "Who are my main competitors, what do they charge, and how can I stand out?",
  content: "Write three Instagram posts about our new opening hours.",
};
const SHOWN = 8;

export function Home() {
  const overview = useApi<Overview>("/api/overview", { refreshInterval: 10_000 });
  const goals = useApi<Goals>("/api/goals", { refreshInterval: 10_000 });
  const [all, setAll] = useState(false);

  if (!overview.data || !goals.data) return <Loading error={overview.error ?? goals.error} />;

  const rows = [...overview.data.runs.map(agentRow), ...goals.data.runs.map(goalRow)].sort((a, b) => b.at - a.at);
  const yours = rows.filter((row) => tone(row.status) === "you");
  const rest = rows.filter((row) => tone(row.status) !== "you");

  return (
    <div className="stack loose">
      {yours.length > 0 && (
        <section className={styles.yours} aria-labelledby="yours">
          <h2 id="yours">{yours.length === 1 ? "One thing needs you" : `${yours.length} things need you`}</h2>
          <RunList rows={yours} />
        </section>
      )}

      {!overview.data.has_profile && (
        <section className={`${styles.yours} ${styles.first}`} aria-labelledby="first">
          <h2 id="first">First, tell us about your business</h2>
          <p className="measure">
            About 25 short questions on what you sell, to whom, and how you like to sound. Every run uses your answers, so the
            results fit your business.
          </p>
          <p>
            <Link className="button" href="/profile/">
              Answer the questions
            </Link>
          </p>
        </section>
      )}
      <Composer agents={overview.data.agents} />

      <section className="stack">
        <h2>Recent work</h2>
        {rest.length === 0 ? (
          <p className="muted">
            {rows.length === 0 ? "Nothing yet. Your runs are listed here once you start one, above or from the " : "Nothing else. Pick your next step from the "}
            <Link href="/goals/">goals</Link>.
          </p>
        ) : (
          <RunList rows={all ? rest : rest.slice(0, SHOWN)} />
        )}
        {rest.length > SHOWN && !all && (
          <p>
            <button type="button" className="link-button" onClick={() => setAll(true)}>
              Show all {rest.length}
            </button>
          </p>
        )}
      </section>
    </div>
  );
}

function Composer({ agents }: { agents: Overview["agents"] }) {
  const router = useRouter();
  const id = useId();
  const { data: session, mutate } = useApi<Session>(SESSION);
  const { busy, error, run } = useAction();
  const [agent, setAgent] = useState(agents[0]?.key ?? "");
  const [message, setMessage] = useState("");
  const left = session?.runs_left ?? 0;

  function start(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      const { id: runId } = await send<{ id: number }>("/api/runs", { agent, message });
      void mutate();
      router.push(`/run/?id=${runId}`);
    });
  }

  return (
    <form className="stack" onSubmit={start}>
      <h1 className={styles.title}>
        <label htmlFor={id}>What should we work on?</label>
      </h1>
      <div className={styles.composer}>
        <textarea
          id={id}
          dir="auto"
          required
          maxLength={4000}
          value={message}
          placeholder={EXAMPLES[agent] ?? ""}
          onChange={(event) => setMessage(event.target.value)}
        />
        <div className={styles.controls}>
          <fieldset className={styles.agents}>
            <legend className="visually-hidden">Kind of work</legend>
            {agents.map(({ key, title }) => (
              <label key={key}>
                <input type="radio" name="agent" value={key} checked={agent === key} onChange={() => setAgent(key)} />
                {title}
              </label>
            ))}
          </fieldset>
          <button className="button" disabled={busy || left === 0}>
            {busy ? "Starting…" : "Start"}
          </button>
        </div>
      </div>
      <Refusal error={error} />
      <p className="muted small">
        Write in any language. A run takes about 5 to 20 minutes. You have {left} of {session?.runs_per_day ?? 0} runs left in
        the next 24 hours.
      </p>
    </form>
  );
}
