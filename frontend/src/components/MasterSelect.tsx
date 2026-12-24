import React from "react";

/** A select of [code, name] pairs that keeps showing a current code missing from the list. */
export function MasterSelect({
  options,
  value,
  onChange,
  empty,
  ...rest
}: {
  options: Array<[string, string]>;
  value: string;
  onChange: (value: string) => void;
  /** Label of the blank choice. */
  empty: string;
} & Omit<React.SelectHTMLAttributes<HTMLSelectElement>, "value" | "onChange">) {
  return (
    <select {...rest} value={value} onChange={(e) => onChange(e.target.value)} className="input">
      <option value="">{empty}</option>
      {value && !options.some(([code]) => code === value) && (
        <option value={value}>{value.toUpperCase()}</option>
      )}
      {options.map(([code, name]) => (
        <option key={code} value={code}>
          {name}
        </option>
      ))}
    </select>
  );
}
