interface Props {
  score: number;
  size?: "sm" | "md" | "lg";
}

export function ScoreBadge({ score, size = "md" }: Props) {
  const color =
    score >= 75
      ? "bg-score-green/20 text-score-green"
      : score >= 50
      ? "bg-score-amber/20 text-score-amber"
      : "bg-score-red/20 text-score-red";

  const sizeClass =
    size === "lg"
      ? "text-3xl px-4 py-2 rounded-xl"
      : size === "sm"
      ? "text-xs px-1.5 py-0.5 rounded"
      : "text-xs px-2 py-0.5 rounded";

  return (
    <span className={`inline-block font-mono font-semibold ${sizeClass} ${color}`}>
      {score}
    </span>
  );
}
