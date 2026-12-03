import Link from "next/link";

type Size = "sm" | "md";

const SIZES: Record<
  Size,
  { mark: string; markText: string; wordmark: string }
> = {
  sm: {
    mark: "w-5 h-5",
    markText: "text-[9px]",
    wordmark: "text-[13px]",
  },
  md: {
    mark: "w-7 h-7 rounded-md",
    markText: "text-[13px]",
    wordmark: "text-base",
  },
};

interface NumiWordmarkProps {
  size?: Size;
  href?: string;
  className?: string;
}

export default function NumiWordmark({
  size = "sm",
  href,
  className = "",
}: NumiWordmarkProps) {
  const s = SIZES[size];
  const inner = (
    <span
      className={`inline-flex items-center gap-2 ${className}`}
      aria-label="Numi"
    >
      <span
        className={`${s.mark} rounded bg-gray-900 flex items-center justify-center shrink-0`}
        aria-hidden="true"
      >
        <span
          className={`text-white ${s.markText} font-bold leading-none`}
        >
          N
        </span>
      </span>
      <span
        className={`text-gray-800 font-medium ${s.wordmark} tracking-tight`}
      >
        Numi
      </span>
    </span>
  );

  if (href) {
    return (
      <Link href={href} className="inline-flex items-center">
        {inner}
      </Link>
    );
  }
  return inner;
}
