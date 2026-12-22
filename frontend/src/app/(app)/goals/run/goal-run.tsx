"use client";

import Link from "next/link";
import { ConfirmButton, Loading, Refusal, Status } from "@/components/feedback";
import { Bidi, Value } from "@/components/value";
import { send, useAction, useApi } from "@/lib/api";
import { digest, resumeText, shown, tone } from "@/lib/goals";
import { WithParam } from "@/lib/params";
import { checkText, humanise, isEmpty, money } from "@/lib/text";
import type { GoalRecord, GoalRun } from "@/lib/types";
import { ApprovalCard } from "./approval";
import styles from "./goal-run.module.css";

export function GoalRunPage() {
  return <WithParam name="id">{(id) => <Run key={id} id={id} />}</WithParam>;
}

function Run({ id }: { id: string }) {
  const known = /^\d+$/.test(id);
  const address = `/api/goal-runs/${id}`;
  const { data, error, mutate } = useApi<GoalRun>(known ? address : null, {
    refreshInterval: (run) => (run && (run.executing || run.status === "running") ? 2500 : 0),
  });
  if (!known) return <Refusal error="No such run." />;
  if (!data) return <Loading error={error} />;
  return (
    <GoalRunView
      run={data}
      act={async (path, body) => {
        await send(`${address}/${path}`, body);
        await mutate();
      }}
    />
  );
}

type Act = (path: string, body?: unknown) => Promise<unknown>;

export function GoalRunView({ run, act }: { run: GoalRun; act: Act }) {
  const latest = run.log.at(-1);
  const answered = run.can_resume && run.status === "waiting_approval";
  return (
    <div className="stack loose">
      <header className="stack">
        <p>
          <Link href="/goals/">All goals</Link>
        </p>
        <div className="row spread">
          <h1>{run.title}</h1>
          {run.can_stop && (
            <ConfirmButton
              label="Stop"
              title="Stop this run?"
              text="A stopped run cannot be continued. What it has saved stays here."
              action="Stop the run"
              onConfirm={() => act("stop")}
            />
          )}
        </div>
        <p className="row">
          <Status tone={run.executing ? "working" : tone(run.status)}>
            {run.executing ? "Working" : answered ? "Ready to resume" : run.status_words}
          </Status>
          <span className="muted small">
            Run {run.id}. Cost {money(run.cost_usd)} of a {money(run.budget_usd)} budget, {run.steps} of {run.max_steps} steps.
          </span>
        </p>
        {run.reason_words && <p>Why: {run.reason_words}.</p>}
        {run.executing && (
          <p className="notice breaks" role="status">
            {latest ? (
              <>
                Last step: <bdi>{latest.summary || humanise(latest.name)}</bdi>
              </>
            ) : (
              "Starting. The first step shows here."
            )}
          </p>
        )}
        <Refusal error={run.error} />
        {run.note && <p className="notice">{run.note}</p>}
      </header>

      {run.pending.map((approval) => (
        <ApprovalCard
          key={approval.id}
          approval={approval}
          lang={run.lang}
          dir={run.dir}
          onAnswer={(body) => act(`approvals/${approval.id}`, body)}
        />
      ))}
      {run.can_resume && <Resume run={run} act={act} />}

      {run.unmet.length > 0 && (
        <section className="stack">
          <h2>Not met yet</h2>
          <ul style={{ paddingInlineStart: "1.25rem" }}>
            {run.unmet.map((text) => (
              <li key={text} dir="auto">
                {checkText(text)}
              </li>
            ))}
          </ul>
        </section>
      )}

      <Results run={run} />
      <Delivery run={run} act={act} />
      <Answers run={run} />
      <Log run={run} />
    </div>
  );
}

function Resume({ run, act }: { run: GoalRun; act: Act }) {
  const { busy, error, run: start } = useAction();
  return (
    <section className={styles.turn}>
      <h2>{run.status === "waiting_approval" ? "Your answer is saved" : "This run can continue"}</h2>
      <p>{resumeText(run)}</p>
      <Refusal error={error} />
      <div>
        <button type="button" className="button" disabled={busy} onClick={() => start(() => act("resume"))}>
          Resume
        </button>
      </div>
    </section>
  );
}

function Results({ run }: { run: GoalRun }) {
  return (
    <section className="stack">
      <div className="row spread">
        <h2>{run.records.length > 0 ? `Results (${run.records.length})` : "Results"}</h2>
        {run.downloads.length > 0 && (
          <p className="row small">
            Download
            {run.downloads.map((name) => (
              <a key={name} href={`/api/goal-runs/${run.id}/files/${name}`} download>
                {name.split(".").at(-1)?.toUpperCase()}
              </a>
            ))}
          </p>
        )}
      </div>
      {run.records.length === 0 ? (
        <p className="muted">Nothing saved yet.</p>
      ) : (
        <ul className={styles.records} lang={run.lang} dir={run.dir}>
          {run.records.map((record) => (
            <li key={record.key}>
              <RecordRow record={record} columns={run.columns} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function RecordRow({ record, columns }: { record: GoalRecord; columns: string[] }) {
  const { headline, preview, facts } = digest(record);
  return (
    <details className={styles.record}>
      <summary>
        <span className={styles.headline}>
          <strong>
            <Bidi text={headline} />
          </strong>
          {facts.map((fact) => (
            <span key={fact} className="muted small">
              <Bidi text={humanise(fact)} />
            </span>
          ))}
        </span>
        {preview && (
          <span className={styles.preview}>
            <Bidi text={preview} />
          </span>
        )}
      </summary>
      <dl className={styles.fields}>
        {[["key", record.key], ["status", humanise(record.status)], ...columns.map((name) => [name, record.data[name]])]
          .filter(([, value]) => !isEmpty(value))
          .map(([name, value]) => (
            <div key={String(name)}>
              <dt dir="ltr">{humanise(String(name))}</dt>
              <dd>
                <Value value={shown(String(name), value)} />
              </dd>
            </div>
          ))}
      </dl>
    </details>
  );
}

function Delivery({ run, act }: { run: GoalRun; act: Act }) {
  const { busy, error, run: start } = useAction();
  if (run.delivery.length === 0 && run.dry_runs.length === 0 && !run.can_redeliver) return null;
  return (
    <section className="stack">
      <h2>Delivery</h2>
      <p className="muted">This is a dry run. Approved items are written to a file, and nothing is sent.</p>
      {run.delivery.length > 0 && (
        <ul className={styles.lines}>
          {run.delivery.map((item) => (
            <li key={item.key}>
              <span className="breaks">
                <bdi>{item.key}</bdi>
              </span>
              <span>{humanise(item.status)}</span>
              <span className="muted">{[humanise(item.channel), item.reason].filter(Boolean).join(": ")}</span>
            </li>
          ))}
        </ul>
      )}
      {run.dry_runs.length > 0 && (
        <p className="row small">
          Dry-run files
          {run.dry_runs.map((name) => (
            <a key={name} href={`/api/goal-runs/${run.id}/outbox/${name}`} download>
              {name}
            </a>
          ))}
        </p>
      )}
      <Refusal error={error} />
      {run.can_redeliver && (
        <div>
          <button type="button" className="button plain" disabled={busy} onClick={() => start(() => act("redeliver"))}>
            Ask me again about what was not delivered
          </button>
        </div>
      )}
    </section>
  );
}

function Answers({ run }: { run: GoalRun }) {
  if (run.answered.length === 0) return null;
  return (
    <section className="stack">
      <h2>Your answers</h2>
      <ul className={styles.lines}>
        {run.answered.map((approval) => (
          <li key={approval.id}>
            <span dir="auto">{approval.question}</span>
            <span>{humanise(approval.status)}</span>
            <span className="muted breaks">{approval.decision?.items?.join(", ")}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Log({ run }: { run: GoalRun }) {
  if (run.log.length === 0) return null;
  return (
    <details className={styles.log}>
      <summary>Every step ({run.log.length})</summary>
      <ol>
        {run.log.map((step) => (
          <li key={step.seq}>
            <span className="muted">{step.seq}</span>
            <span className="breaks">
              <strong>{step.name}</strong> <span className="muted">by {step.agent}</span>
              <br />
              <bdi>{step.summary}</bdi>
              {!isEmpty(step.args) && (
                <code dir="auto">{typeof step.args === "string" ? step.args : JSON.stringify(step.args)}</code>
              )}
            </span>
            <span className="muted">{step.cost_usd > 0 ? `$${step.cost_usd.toFixed(4)}` : ""}</span>
          </li>
        ))}
      </ol>
    </details>
  );
}
