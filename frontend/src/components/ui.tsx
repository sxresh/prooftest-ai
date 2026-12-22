import { useEffect, useRef, type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type Ref } from "react";

type ButtonVariant = "primary" | "secondary" | "danger" | "quiet";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: ButtonVariant;
  leadingIcon?: ReactNode;
  trailingIcon?: ReactNode;
};

export function Button({ variant = "secondary", leadingIcon, trailingIcon, className = "", children, type = "button", ...props }: ButtonProps) {
  return (
    <button className={`ui-button ui-button-${variant} ${className}`.trim()} type={type} {...props}>
      {leadingIcon}{children}{trailingIcon}
    </button>
  );
}

type TextInputProps = InputHTMLAttributes<HTMLInputElement> & {
  label: string;
  helpText?: string;
  error?: string | null;
  leadingIcon?: ReactNode;
  wrapperClassName?: string;
  ref?: Ref<HTMLInputElement>;
};

export function TextInput({ id, label, helpText, error, leadingIcon, wrapperClassName = "", className = "", ref, ...props }: TextInputProps) {
  const inputId = id ?? props.name ?? "ui-input";
  const describedBy = [props["aria-describedby"], error ? `${inputId}-error` : helpText ? `${inputId}-help` : undefined]
    .filter(Boolean).join(" ") || undefined;

  return (
    <div className="ui-field">
      <label htmlFor={inputId}>{label}</label>
      <div className={`ui-input-wrap${error ? " has-error" : ""}${leadingIcon ? " has-icon" : ""} ${wrapperClassName}`.trim()}>
        {leadingIcon}
        <input
          {...props}
          aria-describedby={describedBy}
          aria-invalid={error ? true : props["aria-invalid"]}
          className={`ui-input ${className}`.trim()}
          id={inputId}
          ref={ref}
        />
      </div>
      {error && <p className="ui-field-error" id={`${inputId}-error`} role="alert">{error}</p>}
      {!error && helpText && <p className="ui-field-help" id={`${inputId}-help`}>{helpText}</p>}
    </div>
  );
}

type DialogProps = {
  open: boolean;
  title: string;
  description?: string;
  children: ReactNode;
  onClose: () => void;
};

export function Dialog({ open, title, description, children, onClose }: DialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = "ui-dialog-title";
  const descriptionId = description ? "ui-dialog-description" : undefined;

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  return (
    <dialog
      aria-describedby={descriptionId}
      aria-labelledby={titleId}
      className="ui-dialog"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      ref={dialogRef}
    >
      <div className="ui-dialog-content">
        <h2 id={titleId}>{title}</h2>
        {description && <p id={descriptionId}>{description}</p>}
        {children}
      </div>
    </dialog>
  );
}

export type DataTableColumn<Row> = {
  key: string;
  header: string;
  render: (row: Row) => ReactNode;
  className?: string;
};

export function DataTable<Row>({
  caption,
  rows,
  columns,
  rowKey,
}: {
  caption: string;
  rows: readonly Row[];
  columns: readonly DataTableColumn<Row>[];
  rowKey: (row: Row) => string;
}) {
  return (
    <div className="ui-table-scroll" role="region" aria-label={caption} tabIndex={0}>
      <table className="ui-table">
        <caption className="sr-only">{caption}</caption>
        <thead><tr>{columns.map((column) => <th className={column.className} key={column.key} scope="col">{column.header}</th>)}</tr></thead>
        <tbody>
          {rows.map((row) => <tr key={rowKey(row)}>{columns.map((column) => <td className={column.className} key={column.key}>{column.render(row)}</td>)}</tr>)}
        </tbody>
      </table>
    </div>
  );
}
