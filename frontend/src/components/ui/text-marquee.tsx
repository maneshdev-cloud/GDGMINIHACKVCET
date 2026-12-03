"use client";

import React from "react";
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
@keyframes vd-marquee-slide-vertical {
  to {
    translate: 0 var(--vd-marquee-dest);
  }
}
.vd-marquee {
  display: inline-flex;
  position: relative;
  align-items: center;
  max-width: 100%;
}
.vd-marquee__row {
  display: inline-flex;
  position: relative;
  flex-direction: row;
  align-items: center;
  gap: 8px;
  overflow: hidden;
  max-width: 100%;
}
.vd-marquee__affix {
  display: inline-flex;
  align-items: center;
  white-space: nowrap;
  flex-shrink: 0;
}
.vd-marquee__viewport {
  position: relative;
  width: auto;
  overflow: hidden;
  min-width: 0;
}
.vd-marquee__track {
  position: relative;
  height: 100%;
  width: max-content;
}
.vd-marquee__item {
  display: flex;
  align-items: center;
  white-space: nowrap;
  will-change: transform;
}
@media (prefers-reduced-motion: reduce) {
  .vd-marquee__item {
    animation: none !important;
    translate: 0 0 !important;
  }
  .vd-marquee__item:not(:first-child) {
    display: none !important;
  }
}
`;

export function TextMarquee({
  children,
  speed = 1,
  className,
  prefix,
  suffix,
  height,
  itemHeight = 32,
}: TextMarqueeProps) {
  const items = React.Children.toArray(children);
  const count = items.length;
  const resolvedHeight = height ?? itemHeight;
  const safeSpeed = Number.isFinite(speed) && speed > 0 ? speed : 1;

  return (
    <>
      <style>{MARQUEE_STYLES}</style>
      <div className={cn("vd-marquee", className)}>
        <div className="vd-marquee__row">
          {prefix && <div className="vd-marquee__affix">{prefix}</div>}
          <div
            className="vd-marquee__viewport"
            style={{
              height: `${resolvedHeight}px`,
              maskImage: "linear-gradient(to bottom, transparent 0%, black 25%, black 75%, transparent 100%)",
              WebkitMaskImage: "linear-gradient(to bottom, transparent 0%, black 25%, black 75%, transparent 100%)",
            }}
          >
            <div className="vd-marquee__track">
              {items.map((child, index) => (
                <div
                  key={index}
                  className="vd-marquee__item"
                  style={
                    {
                      height: `${itemHeight}px`,
                      "--vd-marquee-origin": `calc((${count} - ${index}) * 100%)`,
                      "--vd-marquee-dest": `calc((${index} + 1) * -100%)`,
                      "--vd-marquee-duration": `${safeSpeed * Math.max(count, 1)}s`,
                      "--vd-marquee-delay": `calc((var(--vd-marquee-duration) / ${Math.max(count, 1)}) * ${index} - var(--vd-marquee-duration))`,
                      translate: "0 var(--vd-marquee-origin)",
                      animation:
                        count > 1
                          ? "vd-marquee-slide-vertical var(--vd-marquee-duration) var(--vd-marquee-delay) infinite linear"
                          : undefined,
                    } as React.CSSProperties & Record<`--${string}`, string>
                  }
                >
                  {child}
                </div>
              ))}
            </div>
          </div>
          {suffix && <div className="vd-marquee__affix">{suffix}</div>}
        </div>
      </div>
    </>
  );
}

export default TextMarquee;
