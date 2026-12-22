import { useId } from "react";
import { humanise } from "@/lib/text";
import type { FieldValue, FormField } from "@/lib/types";
import styles from "./field.module.css";

type Props = { field: FormField; value: FieldValue | undefined; onChange: (value: FieldValue) => void };

/** One input of a goal, drawn from the server's description of it. The server checks the value. */
export function Field({ field, value, onChange }: Props) {
  const id = useId();
  const hint = field.description + (field.kind === "list" ? " One per line." : "");
  const described = field.description ? `${id}-hint` : undefined;
  const title = (
    <>
      {field.title} {field.required && <span className="muted">(required)</span>}
    </>
  );
  const help = field.description && (
    <p className="muted small" id={described}>
      {hint}
    </p>
  );

  if (field.kind === "checkbox") {
    return (
      <div className="stack tight">
        <label className={styles.tick}>
          <input
            type="checkbox"
            checked={value === true}
            aria-describedby={described}
            onChange={(event) => onChange(event.target.checked)}
          />
          {title}
        </label>
        {help}
      </div>
    );
  }

  if (field.kind === "multi") {
    const chosen = Array.isArray(value) ? value : [];
    return (
      <fieldset className="stack tight" aria-describedby={described}>
        <legend className={styles.legend}>{title}</legend>
        <div className={styles.choices}>
          {field.choices.map((choice) => (
            <label key={choice} className={styles.choice}>
              <input
                type="checkbox"
                checked={chosen.includes(choice)}
                onChange={(event) =>
                  // In the order of the choices, whatever the order they were ticked in.
                  onChange(field.choices.filter((name) => (name === choice ? event.target.checked : chosen.includes(name))))
                }
              />
              {humanise(choice)}
            </label>
          ))}
        </div>
        {help}
      </fieldset>
    );
  }

  const shared = { id, className: "input", required: field.required, "aria-describedby": described };
  const text = Array.isArray(value) ? value.join("\n") : String(value ?? "");
  let control;
  if (field.kind === "select") {
    control = (
      <select {...shared} value={text} onChange={(event) => onChange(event.target.value)}>
        {!field.required && !field.choices.includes(text) && <option value="">Not set</option>}
        {field.choices.map((choice) => (
          <option key={choice} value={choice}>
            {humanise(choice)}
          </option>
        ))}
      </select>
    );
  } else if (field.kind === "textarea" || field.kind === "list") {
    control = (
      <textarea
        {...shared}
        dir="auto"
        maxLength={field.max_length ?? undefined}
        value={text}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  } else if (field.kind === "integer" || field.kind === "number") {
    control = (
      <input
        {...shared}
        className={`input ${styles.number}`}
        type="number"
        step={field.kind === "integer" ? 1 : "any"}
        min={field.minimum ?? undefined}
        max={field.maximum ?? undefined}
        value={text}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  } else {
    control = (
      <input
        {...shared}
        type={field.kind === "date" ? "date" : "text"}
        dir="auto"
        maxLength={field.max_length ?? undefined}
        value={text}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  }

  return (
    <div className="stack tight">
      <label htmlFor={id}>{title}</label>
      {control}
      {help}
    </div>
  );
}
