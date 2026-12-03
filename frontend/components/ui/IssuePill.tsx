"use client";

import { useMessages } from "next-intl";

interface Props {
  issue: string | null | undefined;
}

export function IssuePill({ issue }: Props) {
  const messages = useMessages();
  if (!issue) return null;
  const issueLabels = (messages?.issues ?? {}) as Record<string, string>;
  const label = issueLabels[issue] ?? issue;
  return (
    <span className="inline-block text-xs px-2 py-0.5 rounded bg-gray-100 text-gray-600 font-mono">
      {label}
    </span>
  );
}
