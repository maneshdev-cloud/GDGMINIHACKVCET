import type { SVGProps } from "react";

/**
 * Custom VeriDesk architectural monogram: a balanced 24x24 clinical shield
 * housing live voice bars merged cleanly into a verified check vector.
 */
export function VeriDeskCrest({ size = 24, className, ...rest }: SVGProps<SVGSVGElement> & { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
      {...rest}
    >
      <path
        d="M12 2.5L4.5 5.4V11.6C4.5 16.5 7.7 20.4 12 21.8C16.3 20.4 19.5 16.5 19.5 11.6V5.4L12 2.5Z"
        stroke="currentColor"
        strokeWidth="1.65"
        strokeLinejoin="round"
      />
      <path
        d="M8.5 12V10.5M11.2 14.2V8.8M13.9 13.1V10.1"
        stroke="#2DD4BF"
        strokeWidth="1.75"
        strokeLinecap="round"
      />
      <circle cx="16.3" cy="11.6" r="1.15" fill="#34D399" />
    </svg>
  );
}

/**
 * Minimal architectural acoustic emblem for the empty conversation canvas.
 */
export function AcousticStageIllustration() {
  return (
    <svg
      width="88"
      height="56"
      viewBox="0 0 88 56"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      aria-hidden="true"
      style={{ opacity: 0.72 }}
    >
      <rect
        x="1"
        y="1"
        width="86"
        height="54"
        rx="27"
        stroke="rgba(255,255,255,0.09)"
        strokeWidth="1"
        strokeDasharray="3 3"
      />
      <line x1="22" y1="24" x2="22" y2="32" stroke="#475569" strokeWidth="2.2" strokeLinecap="round" />
      <line x1="30" y1="18" x2="30" y2="38" stroke="#14B8A6" strokeWidth="2.2" strokeLinecap="round" />
      <line x1="38" y1="12" x2="38" y2="44" stroke="#2DD4BF" strokeWidth="2.4" strokeLinecap="round" />
      <line x1="46" y1="20" x2="46" y2="36" stroke="#14B8A6" strokeWidth="2.2" strokeLinecap="round" />
      <line x1="54" y1="15" x2="54" y2="41" stroke="#38BDF8" strokeWidth="2.2" strokeLinecap="round" />
      <line x1="62" y1="22" x2="62" y2="34" stroke="#64748B" strokeWidth="2.2" strokeLinecap="round" />
      <circle cx="70" cy="28" r="2.2" fill="#34D399" />
    </svg>
  );
}
