"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { Loading, Refusal } from "@/components/feedback";
import { Field } from "@/components/field";
import { send, useAction, useApi } from "@/lib/api";
import { WithParam } from "@/lib/params";
import type { FieldValue, GoalForm } from "@/lib/types";

export function StartPage() {
  return <WithParam name="goal">{(key) => <Start key={key} goal={key} />}</WithParam>;
}

function Start({ goal }: { goal: string }) {
  const { data, error } = useApi<GoalForm>(goal ? `/api/goals/${encodeURIComponent(goal)}` : null);
  if (!goal) return <Refusal error="No goal is chosen. Pick one on the Goals page." />;
  if (!data) return <Loading error={error} />;
  return <StartForm form={data} />;
}

export function StartForm({ form }: { form: GoalForm }) {
  const router = useRouter();
  const { busy, error, run } = useAction();
  const [values, setValues] = useState<Record<string, FieldValue>>(form.values);
  const existing = error?.body.existing;

  function start(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      const { id } = await send<{ id: number }>(`/api/goals/${form.key}`, { inputs: values });
      router.push(`/goals/run/?id=${id}`);
    });
  }

  return (
    <div className="stack loose">
      <header className="stack">
        <p>
          <Link href="/goals/">All goals</Link>
        </p>
        <h1>{form.title}</h1>
        <p className="measure">{form.description}</p>
      </header>

      {form.ready ? (
        <form className="stack measure" style={{ gap: "1.75rem" }} onSubmit={start}>
          {form.fields.map((field) => (
            <Field
              key={field.name}
              field={field}
              value={values[field.name]}
              onChange={(value) => setValues((current) => ({ ...current, [field.name]: value }))}
            />
          ))}
          <Refusal error={error}>
            {error?.body.needs_profile === true && <Link href="/profile/">Complete your business answers</Link>}
            {typeof existing === "number" && <Link href={`/goals/run/?id=${existing}`}>Open run {existing}</Link>}
          </Refusal>
          <div className="row">
            <button className="button" disabled={busy || form.runs_left === 0}>
              {busy ? "Starting…" : "Start"}
            </button>
            <span className="muted small">{form.runs_left} runs left in the next 24 hours.</span>
          </div>
        </form>
      ) : (
        <p className="notice measure">This goal is coming soon. It cannot be started yet.</p>
      )}
    </div>
  );
}
