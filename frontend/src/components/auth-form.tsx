"use client";

import Link from "next/link";
import { useEffect, useId, useState, type FormEvent } from "react";
import { send, SESSION, useAction, useApi } from "@/lib/api";
import type { Session } from "@/lib/types";
import { Refusal } from "./feedback";

/** Log in, or create an account (`isNew`). A full page load follows, so no other account's data is kept in memory. */
export function AuthForm({ isNew }: { isNew: boolean }) {
  const id = useId();
  const { data: session } = useApi<Session>(SESSION);
  const { busy, error, run } = useAction();
  const [form, setForm] = useState({ email: "", password: "", code: "" });
  const signedIn = Boolean(session?.user);

  useEffect(() => {
    if (signedIn) window.location.replace("/");
  }, [signedIn]);

  const field = (name: keyof typeof form) => ({
    id: `${id}-${name}`,
    className: "input",
    required: true,
    value: form[name],
    onChange: (event: { target: { value: string } }) => setForm({ ...form, [name]: event.target.value }),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      await send(isNew ? "/api/signup" : "/api/login", form);
      window.location.assign(isNew ? "/profile/" : "/");
    });
  }

  return (
    <form className="stack" onSubmit={submit}>
      <h1>{isNew ? "Create your account" : "Log in"}</h1>
      <Refusal error={error} />
      <div className="stack tight">
        <label htmlFor={`${id}-email`}>Email</label>
        <input {...field("email")} type="email" autoComplete="username" />
      </div>
      <div className="stack tight">
        <label htmlFor={`${id}-password`}>Password</label>
        <input
          {...field("password")}
          type="password"
          minLength={isNew ? 10 : undefined}
          autoComplete={isNew ? "new-password" : "current-password"}
          aria-describedby={isNew ? `${id}-hint` : undefined}
        />
        {isNew && (
          <p className="muted small" id={`${id}-hint`}>
            At least 10 characters.
          </p>
        )}
      </div>
      {isNew && session?.needs_code && (
        <div className="stack tight">
          <label htmlFor={`${id}-code`}>Invite code</label>
          <input {...field("code")} type="text" autoComplete="off" />
        </div>
      )}
      <button className="button" disabled={busy}>
        {isNew ? "Create account" : "Log in"}
      </button>
      <p className="muted">
        {isNew ? "Already have an account? " : "No account yet? "}
        <Link href={isNew ? "/login/" : "/signup/"}>{isNew ? "Log in" : "Create one"}</Link>
      </p>
    </form>
  );
}
