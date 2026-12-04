"use client";

import React, { useEffect, useState } from "react";
import { cn } from "../../lib/utils.ts";

export interface TextMarqueeProps {
  children: React.ReactNode | React.ReactNode[];
  speed?: number;
  className?: string;
  prefix?: React.ReactNode;
  suffix?: React.ReactNode;
  height?: number;
  itemHeight?: number;
}

const MARQUEE_STYLES = `
@keyframes vd-lang-enter {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
.vd-marquee {
  display: inline-flex;
  position: relative;
  align-items: center;
  max-width: 100%;
  min-width: 0;
}
.vd-marquee__row {
  display: inline-flex;
  position: relative;
  flex-direction: row;
  align-items: center;
  gap: 8px;
  overflow: hidden;
  max-width: 100%;
  min-width: 0;
}
.vd-marquee__affix {
  display: inline-flex;
  align-items: center;
  white-space: nowrap;
  flex-shrink: 0;
}
.vd-marquee__viewport {
  position: relative;
  display: inline-flex;
  align-items: center;
  overflow: hidden;
  min-width: 0;
}
.vd-marquee__item {
  display: inline-flex;
  align-items: center;
  white-space: nowrap;
  line-height: 1.4;
  animation: vd-lang-enter 220ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
@media (prefers-reduced-motion: reduce) {
  .vd-marquee__item {
    animation: none !important;
  }
}
`;

export function TextMarquee({
  children,
  speed = 1.6,
  className,
  prefix,
  suffix,
  height,
  itemHeight = 32,
}: TextMarqueeProps) {
  const items = React.Children.toArray(children);
  const count = items.length;
  const [activeIdx, setActiveIdx] = useState(0);
  const resolvedHeight = height ?? itemHeight;
  const dwellMs = Math.max(1400, Math.round((Number.isFinite(speed) && speed > 0 ? speed : 1.5) * 1600));

  useEffect(() => {
    if (count <= 1) return;
    if (typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const id = window.setInterval(() => {
      setActiveIdx((prev) => (prev + 1) % count);
    }, dwellMs);
    return () => window.clearInterval(id);
  }, [count, dwellMs]);

  const current = items[activeIdx % Math.max(count, 1)] ?? null;

  return (
    <>
      <style>{MARQUEE_STYLES}</style>
      <div className={cn("vd-marquee", className)}>
        <div className="vd-marquee__row">
          {prefix && <div className="vd-marquee__affix">{prefix}</div>}
          <div className="vd-marquee__viewport" style={{ minHeight: `${resolvedHeight}px` }}>
            <span key={activeIdx} className="vd-marquee__item">
              {current}
            </span>
          </div>
          {suffix && <div className="vd-marquee__affix">{suffix}</div>}
        </div>
      </div>
    </>
  );
}

export default TextMarquee;
