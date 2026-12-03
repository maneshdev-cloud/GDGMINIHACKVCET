import * as React from "react";
import { cn } from "../../lib/utils.ts";

export type LoaderShape = "sphere" | "swirl" | "ripple";
export type LoaderVariant = "plain" | "blur" | "dither";
export type LoaderSize = "sm" | "default" | "lg";

export interface LoaderProps extends Omit<React.HTMLAttributes<HTMLDivElement>, "color"> {
  /** Visual geometry of the animated orb. */
  shape?: LoaderShape;
  /** Surface finish: crisp core, soft glow halo, or stippled dot finish. */
  variant?: LoaderVariant;
  /** Preset square footprint: sm=22px, default=64px, lg=112px. */
  size?: LoaderSize;
  /** Optional explicit width override. */
  width?: number | string;
  /** Optional explicit height override. */
  height?: number | string;
  /** Animation speed multiplier (1 = default cadence). */
  speed?: number;
  /** Primary emissive colour of the orb. */
  color?: string;
  /** Backdrop/track colour behind the orb. */
  colorBack?: string;
}

const SIZE_MAP: Record<LoaderSize, number> = {
  sm: 22,
  default: 64,
  lg: 112,
};

const LOADER_STYLES = `
@keyframes vd-loader-spin {
  to { transform: rotate(360deg); }
}
@keyframes vd-loader-breathe {
  0%, 100% { transform: scale(0.92); opacity: 0.86; }
  50% { transform: scale(1.04); opacity: 1; }
}
@keyframes vd-loader-ripple {
  0% { transform: scale(0.45); opacity: 0.9; }
  100% { transform: scale(1); opacity: 0; }
}
.vd-loader {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  border-radius: 9999px;
  background: var(--vd-loader-back, transparent);
}
.vd-loader__sphere-glow {
  position: absolute;
  inset: 8%;
  border-radius: 9999px;
  background: radial-gradient(
    circle at 34% 30%,
    #ffffff 0%,
    var(--vd-loader-color) 38%,
    color-mix(in srgb, var(--vd-loader-color) 28%, #020617) 82%,
    transparent 100%
  );
  box-shadow: 0 0 12px color-mix(in srgb, var(--vd-loader-color) 55%, transparent);
  animation: vd-loader-breathe var(--vd-loader-duration, 2.2s) ease-in-out infinite;
}
.vd-loader__sphere-ring {
  position: absolute;
  inset: 0;
  border-radius: 9999px;
  background: conic-gradient(
    from 0deg,
    transparent 0deg 220deg,
    color-mix(in srgb, var(--vd-loader-color) 85%, #ffffff) 310deg,
    transparent 360deg
  );
  -webkit-mask: radial-gradient(farthest-side, transparent calc(100% - 2.5px), #000 calc(100% - 1.5px));
  mask: radial-gradient(farthest-side, transparent calc(100% - 2.5px), #000 calc(100% - 1.5px));
  animation: vd-loader-spin var(--vd-loader-duration, 2.2s) linear infinite;
}
.vd-loader__svg {
  width: 100%;
  height: 100%;
  display: block;
}
.vd-loader__swirl-spin {
  transform-origin: 50% 50%;
  animation: vd-loader-spin var(--vd-loader-duration, 2.2s) linear infinite;
}
.vd-loader__ripple-ring {
  transform-origin: 50% 50%;
  animation: vd-loader-ripple var(--vd-loader-duration, 2.2s) cubic-bezier(0.22, 1, 0.36, 1) infinite;
}
.vd-loader__ripple-ring--delayed {
  animation-delay: calc(var(--vd-loader-duration, 2.2s) * -0.5);
}
@media (prefers-reduced-motion: reduce) {
  .vd-loader__sphere-glow,
  .vd-loader__sphere-ring,
  .vd-loader__swirl-spin,
  .vd-loader__ripple-ring {
    animation: none !important;
  }
}
`;

export function Loader({
  shape = "sphere",
  variant = "plain",
  size = "default",
  width,
  height,
  speed = 1,
  color = "#10b981",
  colorBack = "transparent",
  className,
  style,
  "aria-label": ariaLabel,
  ...rest
}: LoaderProps) {
  const uid = React.useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const px = SIZE_MAP[size];
  const resolvedW = width ?? px;
  const resolvedH = height ?? px;
  const safeSpeed = Number.isFinite(speed) && speed > 0 ? speed : 1;
  const durationSec = (2.4 / safeSpeed).toFixed(2);

  const containerStyle = {
    width: typeof resolvedW === "number" ? `${resolvedW}px` : resolvedW,
    height: typeof resolvedH === "number" ? `${resolvedH}px` : resolvedH,
    opacity: variant === "blur" ? 0.94 : undefined,
    "--vd-loader-color": color,
    "--vd-loader-back": colorBack,
    "--vd-loader-duration": `${durationSec}s`,
    ...style,
  } as React.CSSProperties & Record<`--${string}`, string>;

  return (
    <div
      role={ariaLabel ? "status" : undefined}
      aria-label={ariaLabel}
      aria-hidden={ariaLabel ? undefined : true}
      className={cn("vd-loader", className)}
      style={containerStyle}
      {...rest}
    >
      <style>{LOADER_STYLES}</style>

      {shape === "sphere" && (
        <>
          <span className="vd-loader__sphere-glow" />
          <span className="vd-loader__sphere-ring" />
          {variant === "dither" && (
            <svg className="vd-loader__svg" viewBox="0 0 32 32" aria-hidden="true">
              <defs>
                <pattern id={`vd-dither-${uid}`} width="4" height="4" patternUnits="userSpaceOnUse">
                  <circle cx="1.5" cy="1.5" r="0.6" fill="#0b0f17" fillOpacity="0.45" />
                </pattern>
              </defs>
              <circle cx="16" cy="16" r="11" fill={`url(#vd-dither-${uid})`} />
            </svg>
          )}
        </>
      )}

      {shape === "swirl" && (
        <svg className="vd-loader__svg" viewBox="0 0 32 32" aria-hidden="true">
          <defs>
            <linearGradient id={`vd-swirl-${uid}`} x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stopColor={color} stopOpacity="1" />
              <stop offset="100%" stopColor={color} stopOpacity="0.1" />
            </linearGradient>
          </defs>
          <g className="vd-loader__swirl-spin">
            <circle
              cx="16"
              cy="16"
              r="11.5"
              fill="none"
              stroke={`url(#vd-swirl-${uid})`}
              strokeWidth="2.8"
              strokeLinecap="round"
              strokeDasharray="48 24"
            />
            <circle
              cx="16"
              cy="16"
              r="7.2"
              fill="none"
              stroke={color}
              strokeOpacity="0.55"
              strokeWidth="2"
              strokeLinecap="round"
              strokeDasharray="24 22"
            />
          </g>
          <circle cx="16" cy="16" r="3" fill={color} />
        </svg>
      )}

      {shape === "ripple" && (
        <svg className="vd-loader__svg" viewBox="0 0 32 32" aria-hidden="true">
          <circle
            className="vd-loader__ripple-ring"
            cx="16"
            cy="16"
            r="13"
            fill="none"
            stroke={color}
            strokeWidth="2"
          />
          <circle
            className="vd-loader__ripple-ring vd-loader__ripple-ring--delayed"
            cx="16"
            cy="16"
            r="13"
            fill="none"
            stroke={color}
            strokeWidth="1.6"
          />
          <circle cx="16" cy="16" r="4.2" fill={color} />
        </svg>
      )}
    </div>
  );
}

export default Loader;
