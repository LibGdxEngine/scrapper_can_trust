"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { mutate, SWRConfig } from "swr";
import { Loading, Refusal } from "@/components/feedback";
import { send, useAction, useApi } from "@/lib/api";
import { applies } from "@/lib/goals";
import type { ProfileForm, Question } from "@/lib/types";
import styles from "./profile.module.css";

/**
 * With its own cache, so opening the page always starts from the stored answers.
 * The form copies them once; a copy of what was read before the last save would
 * show the old answers and store them again.
 */
export function ProfilePage() {
  return (
    <SWRConfig value={{ provider: () => new Map() }}>
      <Stored />
    </SWRConfig>
  );
}

function Stored() {
  // Read once: a refresh in the background must not replace what is being typed.
  const { data, error } = useApi<ProfileForm>("/api/profile", {
    revalidateOnFocus: false,
    revalidateOnReconnect: false,
  });
  if (!data) return <Loading error={error} />;
  return <Form form={data} />;
}

export function Form({ form }: { form: ProfileForm }) {
  const router = useRouter();
  const [answers, setAnswers] = useState(form.answers);
  const { busy, error, run } = useAction();
  const sections = [...new Set(form.questions.map((question) => question.section))];

  function save(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      await send("/api/profile", { answers });
      void mutate("/api/overview", undefined); // home's copy may still say that there are no answers
      router.push("/");
    });
  }

  return (
    <form className="stack loose" onSubmit={save}>
      <header className="stack">
        <h1>Your business</h1>
        <p className="measure">
          Every run reads these answers. Fill in what you can: only the questions marked “required” must be answered, and you can
          change them any time.
        </p>
        {form.missing.length > 0 && <p className="notice measure">Goals also need: {form.missing.join(", ")}.</p>}
      </header>

      {sections.map((section) => (
        <section key={section} className={styles.section}>
          <h2>{section}</h2>
          <div className="stack">
            {form.questions
              .filter((question) => question.section === section && applies(question.when, answers))
              .map((question) => (
                <Answer
                  key={question.key}
                  question={question}
                  value={answers[question.key] ?? ""}
                  onChange={(value) => setAnswers((current) => ({ ...current, [question.key]: value }))}
                />
              ))}
          </div>
        </section>
      ))}

      <div className={styles.save}>
        <Refusal error={error} />
        <button className="button" disabled={busy}>
          {busy ? "Saving…" : "Save answers"}
        </button>
      </div>
    </form>
  );
}

function Answer({ question, value, onChange }: { question: Question; value: string; onChange: (value: string) => void }) {
  const id = `q-${question.key}`;
  return (
    <div className="stack tight">
      <label htmlFor={id}>
        {question.text} {question.required && <span className="muted">(required)</span>}
      </label>
      <input
        id={id}
        className="input"
        type="text"
        dir="auto"
        maxLength={2000}
        required={question.required}
        value={value}
        aria-describedby={question.example ? `${id}-example` : undefined}
        onChange={(event) => onChange(event.target.value)}
      />
      {question.example && (
        <p className="muted small" id={`${id}-example`}>
          Example: <bdi>{question.example}</bdi>
        </p>
      )}
    </div>
  );
}
