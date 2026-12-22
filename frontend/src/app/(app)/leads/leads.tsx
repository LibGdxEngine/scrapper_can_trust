"use client";

import Link from "next/link";
import { useRef, useState, type FormEvent } from "react";
import { ConfirmButton, Loading, Refusal } from "@/components/feedback";
import { Bidi, Value, WebLink } from "@/components/value";
import { send, useAction, useApi } from "@/lib/api";
import { contactParts, humanise, isWebUrl, siteOf } from "@/lib/text";
import type { Lead, Leads } from "@/lib/types";
import styles from "./leads.module.css";

export function LeadsPage() {
  const { data, error, mutate } = useApi<Leads>("/api/leads");
  if (!data) return <Loading error={error} />;
  const change = async (path: string, body: unknown) => {
    await send(`/api/leads/${path}`, body);
    await mutate();
  };

  return (
    <div className="stack loose">
      <header className="stack">
        <h1>{data.leads.length > 0 ? `${data.leads.length} ${data.leads.length === 1 ? "lead" : "leads"}` : "Leads"}</h1>
        <p className="measure">
          Businesses your goals found in public listings. Mark what happened with each one: follow-ups are written from it, and a
          lead marked “Do not contact” is never written to.
        </p>
      </header>
      {data.leads.length > 0 ? (
        <ul className={styles.leads}>
          {data.leads.map((lead) => (
            <LeadRow key={lead.key} lead={lead} book={data} change={change} />
          ))}
        </ul>
      ) : (
        <p className="muted">
          No leads yet. <Link href="/goals/start/?goal=find_leads">Set up “Find leads”</Link> to collect the first ones.
        </p>
      )}
    </div>
  );
}

type Change = (path: string, body: unknown) => Promise<unknown>;

export function LeadRow({ lead, book, change }: { lead: Lead; book: Leads; change: Change }) {
  const { busy, error, run } = useAction();
  const own = book.statuses.includes(lead.status);
  const select = useRef<HTMLSelectElement>(null);
  const [choice, setChoice] = useState<string | null>(null);
  const changed = choice !== null && choice !== lead.status;

  function save(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      await change("status", { key: lead.key, status: choice });
      setChoice(null);
      select.current?.focus(); // the button that had the focus is gone
    });
  }

  return (
    <li className={styles.lead}>
      {/* The row reads left to right like the page; each stored text keeps its own direction. */}
      <div className="stack tight">
        <h2 className={styles.company}>
          <bdi lang={book.lang} dir={book.dir}>
            <Bidi text={lead.company} />
          </bdi>
        </h2>
        {lead.region && (
          <p className="muted small">
            <bdi lang={book.lang} dir={book.dir}>
              <Bidi text={lead.region} />
            </bdi>
          </p>
        )}
      </div>
      <ul className={`${styles.contacts} small`}>
        {lead.contacts.length === 0 && <li className="muted">No contact</li>}
        {lead.contacts.map((contact) => {
          const [type, value] = contactParts(contact);
          return (
            <li key={contact} className="breaks">
              <span className="muted">{type}</span> {isWebUrl(value) ? <WebLink href={value} /> : <bdi dir="ltr">{value}</bdi>}
            </li>
          );
        })}
      </ul>
      <div className={styles.actions}>
        {/* Saved by its own button: an arrow key on a closed select already changes the choice. */}
        <form className={styles.status} onSubmit={save}>
          <select
            ref={select}
            className="input"
            aria-label={`Status of ${lead.company}`}
            value={choice ?? lead.status}
            onChange={(event) => setChoice(event.target.value)}
          >
            {!own && (
              <option value={lead.status} disabled>
                {humanise(lead.status)}
              </option>
            )}
            {book.statuses.map((status) => (
              <option key={status} value={status}>
                {humanise(status)}
              </option>
            ))}
          </select>
          {changed && (
            <button className="button" disabled={busy}>
              Save status
            </button>
          )}
        </form>
        <ConfirmButton
          label="Delete"
          className="link-button small"
          ariaLabel={`Delete ${lead.company}`}
          title={`Delete ${lead.company}?`}
          text="Its data and source are removed, and no later run collects it again. This cannot be undone."
          action="Delete the lead"
          onConfirm={() => change("delete", { key: lead.key })}
        />
      </div>
      <p className={`${styles.source} muted small breaks`}>
        Key <bdi dir="ltr">{lead.key}</bdi>, found on{" "}
        {isWebUrl(lead.source_url) ? (
          <WebLink href={lead.source_url}>{siteOf(lead.source_url)}</WebLink>
        ) : (
          <Value value={lead.source_url || "no stored page"} />
        )}
      </p>
      {error && (
        <div className={styles.source}>
          <Refusal error={error} />
        </div>
      )}
    </li>
  );
}
