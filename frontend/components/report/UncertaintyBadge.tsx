// UncertaintyBadge (NUM-853 §5): the one component for surfacing doubt.
// Never blinks, never uses alert colors, never dismissible. The caption
// explains the consequence, not the math.

export function UncertaintyBadge({
  text,
  caption,
}: {
  text: string;
  caption?: string | null;
}) {
  return (
    <div data-testid="uncertainty-badge">
      <span className="inline-block rounded border border-line bg-surface px-2 py-0.5 font-mono text-xs text-ink-soft">
        {text}
      </span>
      {caption && (
        <p className="mt-1 text-xs leading-snug text-ink-faint">{caption}</p>
      )}
    </div>
  );
}
