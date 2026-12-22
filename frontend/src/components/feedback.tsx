"use client";

import { useRef, type ReactNode } from "react";
import { type ApiError, useAction } from "@/lib/api";
import type { Tone } from "@/lib/goals";
import styles from "./feedback.module.css";

export function Refusal({ error, children }: { error: ApiError | string | null | undefined; children?: ReactNode }) {
  if (!error) return null;
  return (
    <div className="notice bad stack tight" role="alert" dir="auto">
      <p>{typeof error === "string" ? error : error.message}</p>
      {children}
    </div>
  );
}

export function Loading({ error }: { error?: ApiError }) {
  if (error) return <Refusal error={error} />;
  return (
    <p className="muted" role="status">
      Loading…
    </p>
  );
}

/** Where a run stands. Only a run that needs its owner is highlighted. */
export function Status({ tone, children }: { tone: Tone; children: ReactNode }) {
  if (tone === "you") return <span className={`mark ${styles.you}`}>{children}</span>;
  return (
    <span className={styles.status} data-tone={tone}>
      <span className={styles.dot} aria-hidden="true" />
      {children}
    </span>
  );
}

type ConfirmProps = {
  label: ReactNode;
  className?: string;
  ariaLabel?: string;
  title: string;
  text: string;
  action: string;
  onConfirm: () => Promise<unknown>;
};

/** A button that asks once more before something that cannot be undone. */
export function ConfirmButton({ label, className = "button plain", ariaLabel, title, text, action, onConfirm }: ConfirmProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const { busy, error, run } = useAction();
  const close = () => dialog.current?.close();

  return (
    <>
      <button type="button" className={className} aria-label={ariaLabel} onClick={() => dialog.current?.showModal()}>
        {label}
      </button>
      <dialog ref={dialog} aria-label={title}>
        <div className="stack">
          <h2 dir="auto">{title}</h2>
          <p>{text}</p>
          <Refusal error={error} />
          <div className="row">
            <button
              type="button"
              className="button danger"
              disabled={busy}
              onClick={async () => {
                if (await run(onConfirm)) close();
              }}
            >
              {action}
            </button>
            <button type="button" className="button plain" onClick={close}>
              Cancel
            </button>
          </div>
        </div>
      </dialog>
    </>
  );
}
