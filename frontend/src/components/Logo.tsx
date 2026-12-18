export function CodeDNALogo({
  compact = false,
  size = 26,
  textClassName = 'text-[16px] text-ink',
}: {
  compact?: boolean;
  size?: number;
  textClassName?: string;
}) {
  return (
    <div className="flex items-center gap-2.5 select-none">
      <svg
        width={size}
        height={size}
        viewBox="0 0 28 28"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
        className="shrink-0"
      >
        <rect x="1" y="1" width="26" height="26" rx="6" fill="#F7F5EF" stroke="#E3DFD5" strokeWidth="1.4" />
        <path
          d="M8.5 7.5C14 7.5 14 20.5 19.5 20.5"
          stroke="#263C48"
          strokeWidth="1.75"
          strokeLinecap="round"
        />
        <path
          d="M8.5 20.5C14 20.5 14 7.5 19.5 7.5"
          stroke="#B86A4B"
          strokeWidth="1.75"
          strokeLinecap="round"
        />
        <circle cx="8.5" cy="7.5" r="2.2" fill="#263C48" />
        <circle cx="19.5" cy="20.5" r="2.2" fill="#263C48" />
        <circle cx="8.5" cy="20.5" r="2.2" fill="#B86A4B" />
        <circle cx="19.5" cy="7.5" r="2.2" fill="#B86A4B" />
      </svg>
      {!compact && (
        <span className={`font-semibold tracking-tight ${textClassName}`}>CodeDNA</span>
      )}
    </div>
  );
}
