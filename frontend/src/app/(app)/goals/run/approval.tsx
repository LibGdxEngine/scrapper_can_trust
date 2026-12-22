"use client";

import { useState } from "react";
import { Refusal } from "@/components/feedback";
import { Bidi, Value } from "@/components/value";
import { useAction } from "@/lib/api";
import { approvalBody, shown } from "@/lib/goals";
import { humanise, isEmpty, splitQuestion } from "@/lib/text";
import type { Approval, ApprovalItem } from "@/lib/types";
import styles from "./goal-run.module.css";

type Props = {
  approval: Approval;
  lang: string;
  dir: "ltr" | "rtl";
  onAnswer: (body: { action: string; items: string[] }) => Promise<unknown>;
};

/** A question the run waits on. The answer is recorded only; Resume continues the run. */
export function ApprovalCard({ approval, lang, dir, onAnswer }: Props) {
  const keys = approval.items.map((item) => item.key);
  const [ticked, setTicked] = useState<ReadonlySet<string>>(() => new Set(keys));
  const { busy, error, run } = useAction();
  const body = approvalBody(keys, ticked);
  const [question, explanation] = splitQuestion(approval.question);
  const hasItems = keys.length > 0;
  const several = keys.length > 1;

  function toggle(key: string, on: boolean) {
    const next = new Set(ticked);
    if (on) next.add(key);
    else next.delete(key);
    setTicked(next);
  }

  return (
    <section className={styles.turn} aria-labelledby={`question-${approval.id}`}>
      <h2 id={`question-${approval.id}`} dir="auto">
        {question}
      </h2>
      {explanation && <p dir="auto">{explanation}</p>}

      {hasItems ? (
        <ul className={styles.drafts}>
          {approval.items.map((item) => (
            <li key={item.key} data-ticked={ticked.has(item.key)}>
              <label className={styles.pick}>
                <input
                  type="checkbox"
                  checked={ticked.has(item.key)}
                  onChange={(event) => toggle(item.key, event.target.checked)}
                />
                <bdi className="breaks">{item.key}</bdi>
              </label>
              <div lang={lang} dir={dir}>
                <Draft item={item} />
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <dl className={styles.fields}>
          {Object.entries(approval.details)
            .filter(([, value]) => !isEmpty(value))
            .map(([name, value]) => (
              <div key={name}>
                <dt>{humanise(name)}</dt>
                <dd>
                  <Value value={value} />
                </dd>
              </div>
            ))}
        </dl>
      )}

      <Refusal error={error} />
      <div className="row">
        <button type="button" className="button" disabled={busy || body === null} onClick={() => body && run(() => onAnswer(body))}>
          {!several ? "Approve" : ticked.size === keys.length ? `Approve all ${keys.length}` : `Approve ${ticked.size} of ${keys.length}`}
        </button>
        <button
          type="button"
          className="button plain"
          disabled={busy}
          onClick={() => run(() => onAnswer({ action: "reject", items: [] }))}
        >
          {several ? "Reject all" : "Reject"}
        </button>
        <span className="small">
          {several ? "What you leave unticked is not approved. " : ""}Your answer is saved; then press Resume.
        </span>
      </div>
    </section>
  );
}

const isLong = (value: unknown) => typeof value === "string" && (value.length > 90 || value.includes("\n"));

/** What would go out: the short parts as a header, the text as the reader would see it. */
function Draft({ item }: { item: ApprovalItem }) {
  const parts = Object.entries(item.payload).filter(([, value]) => !isEmpty(value));
  if (parts.length === 0) {
    return (
      <p className="prewrap breaks">
        <Bidi text={item.text} />
      </p>
    );
  }
  return (
    <div className="stack">
      <dl className={styles.envelope}>
        {parts
          .filter(([, value]) => !isLong(value))
          .map(([name, value]) => (
            <div key={name}>
              <dt dir="ltr">{humanise(name)}</dt>
              <dd>
                <Value value={shown(name, value)} />
              </dd>
            </div>
          ))}
      </dl>
      {parts
        .filter(([, value]) => isLong(value))
        .map(([name, value]) => (
          <p key={name}>
            <Value value={value} />
          </p>
        ))}
    </div>
  );
}
