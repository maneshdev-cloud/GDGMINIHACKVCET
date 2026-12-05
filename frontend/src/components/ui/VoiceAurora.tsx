import { useEffect, useRef } from "react";
import { getSharedAudioContext } from "../../lib/media.ts";

export interface VoiceAuroraProps {
  /** Whether a voice call or live telemetry session is active. */
  active: boolean;
  /** Live assistant state (idle, listening, thinking, speaking, reconnecting). */
  voiceState: string;
  /** Changing key pulses the aurora smoothly whenever telemetry/mock events stream in. */
  telemetryPulseKey?: string | number;
  /** Active caller microphone MediaStreamTrack (analyzed non-destructively via Web Audio). */
  localStreamTrack?: MediaStreamTrack | null;
  /** Active remote agent audio MediaStreamTrack (analyzed non-destructively via Web Audio). */
  remoteStreamTrack?: MediaStreamTrack | null;
  /** When true, caller microphone contribution stays silenced cleanly. */
  micMuted?: boolean;
  /** Throttled normalized energy callback (0..1) to boost sibling indicators without frame churn. */
  onEnergyChange?: (energy: number) => void;
}

interface AnalyzerBinding {
  source: MediaStreamAudioSourceNode;
  analyser: AnalyserNode;
  stream: MediaStream;
}

function measureTrackRmsAndCentroid(
  analyser: AnalyserNode | null,
  timeBuf: Uint8Array<ArrayBuffer>,
  freqBuf: Uint8Array<ArrayBuffer>,
): { energy: number; centroid: number } {
  if (!analyser) return { energy: 0, centroid: 0.35 };
  analyser.getByteTimeDomainData(timeBuf);
  let sumSq = 0;
  for (let i = 0; i < timeBuf.length; i++) {
    const centered = (timeBuf[i] - 128) / 128;
    sumSq += centered * centered;
  }
  const rms = Math.sqrt(sumSq / timeBuf.length);
  // Subtle noise gate prevents background room hum from pulsing the ribbon when silent
  const gated = Math.max(0, rms - 0.012);
  const energy = Math.min(1, gated * 5.2);

  analyser.getByteFrequencyData(freqBuf);
  let magSum = 0;
  let weightedSum = 0;
  const maxBin = Math.min(freqBuf.length, 72);
  for (let i = 1; i < maxBin; i++) {
    const mag = freqBuf[i];
    if (mag > 6) {
      magSum += mag;
      weightedSum += i * mag;
    }
  }
  const centroid = magSum > 0 ? Math.min(1, weightedSum / (magSum * maxBin)) : 0.35;
  return { energy, centroid };
}

/**
 * Audio-reactive Cortana / Google-AI-inspired horizontal aurora wave bar powered
 * by native Web Audio API (`AudioContext` + `AnalyserNode`, `fftSize = 256`).
 */
export function VoiceAurora({
  active,
  voiceState,
  telemetryPulseKey,
  localStreamTrack,
  remoteStreamTrack,
  micMuted = false,
  onEnergyChange,
}: VoiceAuroraProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const ctxRef = useRef<AudioContext | null>(null);
  const localBindingRef = useRef<AnalyzerBinding | null>(null);
  const remoteBindingRef = useRef<AnalyzerBinding | null>(null);

  const activeRef = useRef(active);
  const stateRef = useRef(voiceState);
  const mutedRef = useRef(micMuted);
  const onEnergyRef = useRef(onEnergyChange);
  const telemetryBurstRef = useRef(0);
  const kickLoopRef = useRef<() => void>(() => {});

  useEffect(() => {
    activeRef.current = active;
    kickLoopRef.current();
  }, [active]);

  useEffect(() => {
    stateRef.current = voiceState;
    kickLoopRef.current();
  }, [voiceState]);

  useEffect(() => {
    mutedRef.current = micMuted;
    kickLoopRef.current();
  }, [micMuted]);

  useEffect(() => {
    onEnergyRef.current = onEnergyChange;
  }, [onEnergyChange]);

  useEffect(() => {
    if (telemetryPulseKey === undefined || telemetryPulseKey === "" || telemetryPulseKey === 0) return;
    telemetryBurstRef.current = 0.82;
    kickLoopRef.current();
  }, [telemetryPulseKey]);

  // Attach/detach Web Audio AnalyserNode bindings cleanly whenever tracks change or call ends.
  useEffect(() => {
    const detachBinding = (bindingRef: React.MutableRefObject<AnalyzerBinding | null>) => {
      const existing = bindingRef.current;
      if (!existing) return;
      try {
        existing.source.disconnect();
      } catch {
        // node already disconnected
      }
      try {
        existing.analyser.disconnect();
      } catch {
        // node already disconnected
      }
      bindingRef.current = null;
    };

    const hasLocal = Boolean(active && !micMuted && localStreamTrack && localStreamTrack.readyState === "live");
    const hasRemote = Boolean(active && remoteStreamTrack && remoteStreamTrack.readyState === "live");

    if (!hasLocal && !hasRemote) {
      detachBinding(localBindingRef);
      detachBinding(remoteBindingRef);
      return;
    }

    const audioCtx = getSharedAudioContext();
    if (!audioCtx) return;
    if (audioCtx.state === "suspended") {
      void audioCtx.resume().catch(() => {});
    }

    const bindTrack = (
      track: MediaStreamTrack | null | undefined,
      shouldBind: boolean,
      targetRef: React.MutableRefObject<AnalyzerBinding | null>,
    ) => {
      detachBinding(targetRef);
      if (!shouldBind || !track || track.readyState !== "live") return;
      try {
        const stream = new MediaStream([track]);
        const source = audioCtx.createMediaStreamSource(stream);
        const analyser = audioCtx.createAnalyser();
        analyser.fftSize = 256;
        analyser.smoothingTimeConstant = 0.72;
        // Connect strictly source -> analyser (never to audioCtx.destination to avoid mic/speaker feedback)
        source.connect(analyser);
        targetRef.current = { source, analyser, stream };
      } catch {
        detachBinding(targetRef);
      }
    };

    bindTrack(localStreamTrack, hasLocal, localBindingRef);
    bindTrack(remoteStreamTrack, hasRemote, remoteBindingRef);
    if (hasLocal || hasRemote) {
      kickLoopRef.current();
    }

    return () => {
      detachBinding(localBindingRef);
      detachBinding(remoteBindingRef);
    };
  }, [active, micMuted, localStreamTrack, remoteStreamTrack]);

  // Shared browser AudioContext stays managed globally in lib/media.ts so no hardware handles leak.
  useEffect(() => {
    return () => {
      ctxRef.current = null;
    };
  }, []);

  // High-DPI 2D Aurora Horizon Canvas Animation Loop
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx2d = canvas.getContext("2d");
    if (!ctx2d) return;

    const reduceMotion =
      typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    let widthCss = Math.max(240, canvas.clientWidth || 480);
    let heightCss = Math.max(28, canvas.clientHeight || 36);
    let stepPx = Math.max(6, Math.floor(widthCss / 56));
    let envLut: number[] = [];
    const rebuildEnvelopeLut = () => {
      stepPx = Math.max(6, Math.floor(widthCss / 56));
      const next: number[] = [];
      for (let x = 0; x <= widthCss; x += stepPx) {
        const u = x / widthCss;
        next.push(Math.pow(Math.sin(u * Math.PI), 1.35));
      }
      envLut = next;
    };
    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      widthCss = Math.max(240, canvas.clientWidth || 480);
      heightCss = Math.max(28, canvas.clientHeight || 36);
      canvas.width = Math.round(widthCss * dpr);
      canvas.height = Math.round(heightCss * dpr);
      ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
      rebuildEnvelopeLut();
    };
    resize();

    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(resize) : null;
    ro?.observe(canvas);

    const freqBuf = new Uint8Array(new ArrayBuffer(128));
    const timeBuf = new Uint8Array(new ArrayBuffer(256));

    let raf = 0;
    let phase = 0;
    let smoothEnergy = 0;
    let smoothCentroid = 0.35;
    let smoothSpeakerBlend = 0; // 0 = cool caller/listening cyan-teal, 1 = agent emerald-violet
    let lastTs = performance.now();
    let lastNotifyTs = 0;
    let lastNotifiedEnergy = -1;

    const drawRibbon = (
      now: number,
      energy: number,
      centroid: number,
      speakerBlend: number,
      reduced: boolean,
    ) => {
      const dt = Math.min((now - lastTs) / 1000, 0.08);
      lastTs = now;

      const isWorking = stateRef.current === "thinking" || stateRef.current === "reconnecting";
      const speedFactor = (activeRef.current ? 1.15 : 0.45) + energy * 3.1 + centroid * 0.9 + (isWorking ? 0.65 : 0);
      if (!reduced) {
        phase = (phase + dt * speedFactor) % (Math.PI * 200);
      }

      ctx2d.clearRect(0, 0, widthCss, heightCss);
      const midY = heightCss * 0.56;

      // Ambient horizon base glow beneath waves
      const glowAlpha = (activeRef.current ? 0.24 : 0.1) + energy * 0.44;
      const horizonGrad = ctx2d.createLinearGradient(0, 0, widthCss, 0);
      if (stateRef.current === "reconnecting") {
        horizonGrad.addColorStop(0, `rgba(245, 158, 11, 0)`);
        horizonGrad.addColorStop(0.5, `rgba(251, 191, 36, ${glowAlpha.toFixed(3)})`);
        horizonGrad.addColorStop(1, `rgba(245, 158, 11, 0)`);
      } else {
        horizonGrad.addColorStop(0, `rgba(45, 212, 191, 0)`);
        horizonGrad.addColorStop(0.28, `rgba(56, 189, 248, ${(glowAlpha * (1 - speakerBlend * 0.25)).toFixed(3)})`);
        horizonGrad.addColorStop(0.52, `rgba(45, 212, 191, ${Math.min(0.85, glowAlpha * 1.15).toFixed(3)})`);
        horizonGrad.addColorStop(0.75, `rgba(129, 140, 248, ${(glowAlpha * (0.45 + speakerBlend * 0.55)).toFixed(3)})`);
        horizonGrad.addColorStop(1, `rgba(167, 139, 250, 0)`);
      }

      ctx2d.fillStyle = horizonGrad;
      ctx2d.fillRect(0, midY - 1.5, widthCss, 3);

      const layers = [
        {
          ampBase: 2.2,
          ampBoost: 11.5,
          freq: 2.3 + centroid * 0.8,
          phaseMul: 1.0,
          stroke: stateRef.current === "reconnecting" ? "rgba(251, 191, 36, 0.72)" : "rgba(45, 212, 191, 0.84)",
          fillTop: "rgba(45, 212, 191, 0.22)",
          lineWidth: 2,
          glow: 10,
        },
        {
          ampBase: 1.6,
          ampBoost: 9.2,
          freq: 3.4 + centroid * 1.1,
          phaseMul: -1.35,
          stroke: "rgba(56, 189, 248, 0.74)",
          fillTop: "rgba(56, 189, 248, 0.14)",
          lineWidth: 1.5,
          glow: 8,
        },
        {
          ampBase: 1.2,
          ampBoost: 7.4,
          freq: 4.7 + centroid * 1.4,
          phaseMul: 1.75,
          stroke: speakerBlend > 0.35 ? "rgba(167, 139, 250, 0.68)" : "rgba(52, 211, 153, 0.66)",
          fillTop: "rgba(129, 140, 248, 0.10)",
          lineWidth: 1.25,
          glow: 6,
        },
      ];

      for (const layer of layers) {
        const amp = (activeRef.current ? layer.ampBase : layer.ampBase * 0.55) + energy * layer.ampBoost;
        ctx2d.save();
        ctx2d.beginPath();
        ctx2d.lineWidth = layer.lineWidth;
        ctx2d.strokeStyle = layer.stroke;

        for (let x = 0, idx = 0; x <= widthCss; x += stepPx, idx++) {
          const u = x / widthCss;
          const envelope = envLut[idx] ?? 0;
          const wave =
            Math.sin(u * Math.PI * layer.freq + phase * layer.phaseMul) * 0.65 +
            Math.cos(u * Math.PI * (layer.freq * 1.6) - phase * (layer.phaseMul * 0.8)) * 0.35;
          const y = midY + wave * amp * envelope;
          if (x === 0) ctx2d.moveTo(x, y);
          else ctx2d.lineTo(x, y);
        }
        ctx2d.stroke();

        // Soft fill skirt toward the horizon baseline (no heavy shadowBlur passes so multi-tab laptops & phones stay 0-glitch)
        ctx2d.lineTo(widthCss, midY);
        ctx2d.lineTo(0, midY);
        ctx2d.closePath();
        ctx2d.fillStyle = layer.fillTop;
        ctx2d.fill();
        ctx2d.restore();
      }
    };

    if (reduceMotion) {
      drawRibbon(performance.now(), 0.08, 0.35, stateRef.current === "speaking" ? 1 : 0, true);
      return () => {
        ro?.disconnect();
      };
    }

    const FRAME_MIN_MS = 40; // ~25 fps saves main-thread/GPU overhead while keeping waves responsive
    let lastDrawAt = -Infinity;

    const tick = (now: number) => {
      raf = 0;
      if (typeof document !== "undefined" && document.visibilityState === "hidden") {
        return;
      }
      if (now - lastDrawAt < FRAME_MIN_MS) {
        raf = requestAnimationFrame(tick);
        return;
      }
      lastDrawAt = now;
      const dt = Math.min((now - lastTs) / 1000, 0.08);
      const localSample = mutedRef.current
        ? { energy: 0, centroid: 0.35 }
        : measureTrackRmsAndCentroid(localBindingRef.current?.analyser ?? null, timeBuf, freqBuf);
      const remoteSample = measureTrackRmsAndCentroid(
        remoteBindingRef.current?.analyser ?? null,
        timeBuf,
        freqBuf,
      );

      // Decay incoming telemetry event burst smoothly so simulated/event turns visibly drive the wave
      telemetryBurstRef.current = Math.max(0, telemetryBurstRef.current - dt * 1.45);
      const hasTelemetry = activeRef.current || telemetryBurstRef.current > 0.04;

      const stateCadence = hasTelemetry
        ? stateRef.current === "speaking"
          ? 0.34 + 0.16 * Math.sin(now * 0.008)
          : stateRef.current === "thinking" || stateRef.current === "reconnecting"
            ? 0.26 + 0.12 * Math.sin(now * 0.0065)
            : stateRef.current === "listening"
              ? 0.18 + 0.08 * Math.sin(now * 0.0045)
              : 0.06
        : 0;

      const targetEnergy = Math.min(
        1,
        Math.max(localSample.energy, remoteSample.energy, stateCadence, telemetryBurstRef.current),
      );
      const remoteDominant = remoteSample.energy >= localSample.energy;
      const targetCentroid =
        localSample.energy > 0.03 || remoteSample.energy > 0.03
          ? remoteDominant
            ? remoteSample.centroid
            : localSample.centroid
          : 0.35 + 0.35 * telemetryBurstRef.current;
      const targetBlend = stateRef.current === "speaking" || (remoteSample.energy > 0.08 && remoteDominant) ? 1 : 0;

      const rate = targetEnergy > smoothEnergy ? 14 : 6.5;
      const alpha = 1 - Math.exp(-dt * rate);
      smoothEnergy += (targetEnergy - smoothEnergy) * alpha;
      smoothCentroid += (targetCentroid - smoothCentroid) * (1 - Math.exp(-dt * 8));
      smoothSpeakerBlend += (targetBlend - smoothSpeakerBlend) * (1 - Math.exp(-dt * 6));

      drawRibbon(now, smoothEnergy, smoothCentroid, smoothSpeakerBlend, false);

      if (onEnergyRef.current && now - lastNotifyTs > 90) {
        if (Math.abs(smoothEnergy - lastNotifiedEnergy) > 0.035) {
          lastNotifiedEnergy = smoothEnergy;
          lastNotifyTs = now;
          onEnergyRef.current(smoothEnergy);
        }
      }

      const stillMoving =
        activeRef.current ||
        telemetryBurstRef.current > 0.01 ||
        smoothEnergy > 0.01 ||
        (!mutedRef.current && Boolean(localBindingRef.current)) ||
        Boolean(remoteBindingRef.current);

      if (stillMoving) {
        raf = requestAnimationFrame(tick);
      }
    };

    kickLoopRef.current = () => {
      if (!raf && (typeof document === "undefined" || document.visibilityState === "visible")) {
        lastTs = performance.now();
        raf = requestAnimationFrame(tick);
      }
    };

    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        kickLoopRef.current();
      } else if (raf) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
    };
    document.addEventListener("visibilitychange", onVisibilityChange);

    // Draw initial frame and only continue looping when active/animating
    kickLoopRef.current();

    return () => {
      cancelAnimationFrame(raf);
      kickLoopRef.current = () => {};
      document.removeEventListener("visibilitychange", onVisibilityChange);
      ro?.disconnect();
    };
  }, []);

  return (
    <div
      className={`voice-aurora-strip ${active ? "is-active" : "is-idle"}`}
      data-state={voiceState}
      aria-hidden="true"
    >
      <canvas ref={canvasRef} className="voice-aurora-canvas" />
    </div>
  );
}

export default VoiceAurora;
