export interface ChipProps {
  label: string;
  /** Shows a remove button labelled "Remove <label>". */
  onRemove?: () => void;
  tone?: "default" | "only" | "never" | "prefer";
  disabled?: boolean;
}

export function Chip({
  label,
  onRemove,
  tone = "default",
  disabled,
}: ChipProps) {
  return (
    <span className={`chip chip-${tone}`}>
      {label}
      {onRemove && (
        <button
          type="button"
          className="chip-remove"
          aria-label={`Remove ${label}`}
          disabled={disabled}
          onClick={onRemove}
        >
          ×
        </button>
      )}
    </span>
  );
}
