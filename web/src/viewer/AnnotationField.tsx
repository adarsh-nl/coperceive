// SPDX-License-Identifier: Apache-2.0
import { useId } from "react";
import { IDENTIFIER_INPUT_PROPS } from "../desktop/identifierProps";

/** One labelled text field. Its problem, if any, is its description, outside the label, so
 *  the field's name stays the label alone. */
export default function Field({
  name,
  label,
  value,
  error,
  onChange,
  numeric = true,
}: {
  name: string;
  label: string;
  value: string;
  error?: string;
  onChange: (value: string) => void;
  numeric?: boolean;
}) {
  const id = useId();
  const inputId = `${id}-input`;
  const problemId = `${id}-problem`;
  return (
    <div className="edit-field">
      <label htmlFor={inputId}>{label}</label>
      <input
        {...IDENTIFIER_INPUT_PROPS}
        id={inputId}
        type="text"
        name={name}
        inputMode={numeric ? "decimal" : "text"}
        value={value}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? problemId : undefined}
        onChange={(event) => onChange(event.target.value)}
      />
      {error ? (
        <span className="edit-problem" id={problemId}>
          {error}
        </span>
      ) : null}
    </div>
  );
}
