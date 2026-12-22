"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { ConfirmButton, Loading, Refusal, Status } from "@/components/feedback";
import { FileList } from "@/components/file-list";
import { Report } from "@/components/report";
import { send, useAction, useApi } from "@/lib/api";
import { AGENT_WORDS, tone } from "@/lib/goals";
import { WithParam } from "@/lib/params";
import { money } from "@/lib/text";
import type { AgentRun } from "@/lib/types";
import styles from "./agent-run.module.css";

const ACTIVE = ["queued", "running", "waiting"];

export function AgentRunPage() {
  return <WithParam name="id">{(id) => <Run key={id} id={id} />}</WithParam>;
}

function Run({ id }: { id: string }) {
  const known = /^\d+$/.test(id);
  const address = `/api/runs/${id}`;
  const { data, error, mutate } = useApi<AgentRun>(known ? address : null, {
    refreshInterval: (run) => (run && ACTIVE.includes(run.status) ? 2500 : 0),
  });
  if (!known) return <Refusal error="No such run." />;
  if (!data) return <Loading error={error} />;
  return (
    <AgentRunView
      run={data}
      act={async (path, body) => {
        await send(`${address}/${path}`, body);
        await mutate();
      }}
    />
  );
}

type Act = (path: string, body?: unknown) => Promise<unknown>;

export function AgentRunView({ run, act }: { run: AgentRun; act: Act }) {
  const retry = useAction();
  return (
    <div className="stack loose">
      <header className="stack">
        <p>
          <Link href="/">Home</Link>
        </p>
        <div className="row spread">
          <h1>{run.title}</h1>
          {run.can_stop && (
            <ConfirmButton
              label="Stop"
              title="Stop this run?"
              text="A stopped run cannot be continued. Files it has already written stay."
              action="Stop the run"
              onConfirm={() => act("stop")}
            />
          )}
        </div>
        <p className="row">
          <Status tone={tone(run.status)}>{AGENT_WORDS[run.status] ?? run.status}</Status>
          <span className="muted small">Estimated cost {money(run.cost)}</span>
        </p>
        <p className="prewrap breaks measure" dir="auto">
          {run.message}
        </p>
      </header>

      {run.question && <Question key={run.question} question={run.question} act={act} />}

      {run.error && (
        <div className="stack">
          <Refusal error={run.error} />
          {run.can_retry && (
            <div>
              <button type="button" className="button" disabled={retry.busy} onClick={() => retry.run(() => act("retry"))}>
                Retry from where it stopped
              </button>
            </div>
          )}
          <Refusal error={retry.error} />
        </div>
      )}

      {run.reply && (
        <section className="stack">
          <h2>Result</h2>
          <Report text={run.reply} />
        </section>
      )}

      {run.files.length > 0 && (
        <section className="stack">
          <h2>Files</h2>
          <FileList files={run.files} />
        </section>
      )}

      <section className="stack">
        <h2>Progress</h2>
        <Log lines={run.log} active={ACTIVE.includes(run.status)} />
      </section>
    </div>
  );
}

function Question({ question, act }: { question: string; act: Act }) {
  const [answer, setAnswer] = useState("");
  const { busy, error, run } = useAction();

  function submit(event: FormEvent) {
    event.preventDefault();
    void run(() => act("answer", { answer }));
  }

  return (
    <form className={styles.question} onSubmit={submit}>
      <h2>The agent has a question</h2>
      <label htmlFor="answer" className="prewrap breaks" dir="auto">
        {question}
      </label>
      <textarea
        id="answer"
        className="input"
        dir="auto"
        required
        maxLength={4000}
        value={answer}
        onChange={(event) => setAnswer(event.target.value)}
      />
      <Refusal error={error} />
      <button className="button" disabled={busy}>
        Send answer
      </button>
    </form>
  );
}

function Log({ lines, active }: { lines: string[]; active: boolean }) {
  const box = useRef<HTMLPreElement>(null);
  const atEnd = useRef(true);

  // Follow the newest line, unless the reader has scrolled up.
  useEffect(() => {
    if (atEnd.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [lines]); // not its length: the server keeps the newest lines only, so a long log stops growing

  if (lines.length === 0) {
    return (
      <p className="muted">
        {active ? "Starting…" : "The progress log was kept only while the server ran. This run ended before its last restart."}
      </p>
    );
  }
  return (
    <pre
      ref={box}
      className={styles.log}
      tabIndex={0}
      aria-label="Progress log"
      onScroll={({ currentTarget: { scrollTop, clientHeight, scrollHeight } }) => {
        atEnd.current = scrollTop + clientHeight >= scrollHeight - 10;
      }}
    >
      {lines.join("\n")}
    </pre>
  );
}
