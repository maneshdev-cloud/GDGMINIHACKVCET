import { MediaDeviceFailure } from "livekit-client";

export const VOICE_AUDIO_CAPTURE_OPTIONS = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
} as const;

export type MediaIssueKind =
  | "insecure"
  | "permission_denied"
  | "not_found"
  | "busy"
  | "other";

export interface MediaIssue {
  kind: MediaIssueKind;
  title: string;
  message: string;
  canRetry: boolean;
}

const INSECURE_CONTEXT_ISSUE: MediaIssue = {
  kind: "insecure",
  title: "HTTPS required for microphone access",
  message:
    "Mobile and desktop browsers block microphone access on plain HTTP network addresses. Open VeriDesk over HTTPS or localhost to place a voice call.",
  canRetry: false,
};

let sharedAudioCtx: AudioContext | null = null;

/**
 * Return the single shared browser AudioContext reused across unlock and waveform analysis.
 */
export function getSharedAudioContext(): AudioContext | null {
  if (typeof window === "undefined") return null;
  try {
    const AudioCtor =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtor) return null;
    if (!sharedAudioCtx || sharedAudioCtx.state === "closed") {
      sharedAudioCtx = new AudioCtor();
    }
    return sharedAudioCtx;
  } catch {
    return null;
  }
}

/**
 * Returns an actionable notice if the page is loaded on an insecure HTTP LAN origin
 * where browsers block navigator.mediaDevices / microphone access.
 */
export function getInsecureContextIssue(): MediaIssue | null {
  if (typeof window !== "undefined" && !window.isSecureContext) {
    return INSECURE_CONTEXT_ISSUE;
  }
  return null;
}

/**
 * Normalize DOM getUserMedia / LiveKit device errors into calm patient-facing recovery states.
 */
export function classifyMediaError(err: unknown): MediaIssue {
  const insecure = getInsecureContextIssue();
  if (insecure) return insecure;

  const name =
    typeof err === "object" && err !== null && "name" in err
      ? String((err as { name?: unknown }).name ?? "")
      : "";
  const msg =
    err instanceof Error
      ? err.message
      : typeof err === "string"
        ? err
        : String(err ?? "");
  const lower = `${name} ${msg}`.toLowerCase();

  if (
    name === "NotAllowedError" ||
    name === "PermissionDeniedError" ||
    name === "SecurityError" ||
    lower.includes("permission") ||
    lower.includes("notallowed") ||
    lower.includes("denied")
  ) {
    return {
      kind: "permission_denied",
      title: "Microphone access is blocked",
      message:
        "Microphone access is blocked. Tap the lock/settings icon in your browser address bar to allow mic access, then tap Retry.",
      canRetry: true,
    };
  }

  if (
    name === "NotFoundError" ||
    name === "DevicesNotFoundError" ||
    name === "OverconstrainedError" ||
    lower.includes("notfound") ||
    lower.includes("no device") ||
    lower.includes("requested device not found")
  ) {
    return {
      kind: "not_found",
      title: "No microphone detected",
      message:
        "No usable microphone was found on this device. Connect a headset or check system mic settings, then tap Retry.",
      canRetry: true,
    };
  }

  if (
    name === "NotReadableError" ||
    name === "TrackStartError" ||
    name === "AbortError" ||
    lower.includes("notreadable") ||
    lower.includes("in use") ||
    lower.includes("could not start audio source")
  ) {
    return {
      kind: "busy",
      title: "Microphone is busy or unavailable",
      message:
        "Another app or browser tab may be using your microphone. Close other audio apps and tap Retry.",
      canRetry: true,
    };
  }

  return {
    kind: "other",
    title: "Could not access microphone",
    message: msg ? `Audio hardware error: ${msg}` : "Check your microphone settings and tap Retry.",
    canRetry: true,
  };
}

/**
 * Map LiveKit's MediaDeviceFailure enum cleanly onto the shared recovery UI model.
 */
export function classifyLiveKitFailure(failure?: MediaDeviceFailure): MediaIssue {
  const insecure = getInsecureContextIssue();
  if (insecure) return insecure;

  switch (failure) {
    case MediaDeviceFailure.PermissionDenied:
      return classifyMediaError({ name: "PermissionDeniedError" });
    case MediaDeviceFailure.NotFound:
      return classifyMediaError({ name: "NotFoundError" });
    case MediaDeviceFailure.DeviceInUse:
      return classifyMediaError({ name: "NotReadableError" });
    default:
      return classifyMediaError("Please check your browser microphone permission and hardware.");
  }
}

/**
 * Must be called synchronously inside a user tap/click handler so iOS Safari and Android Chrome
 * unlock Web Audio / agent speaker playback before any async network awaits complete.
 */
export function unlockWebAudio(): void {
  if (typeof window === "undefined") return;
  try {
    const ctx = getSharedAudioContext();
    if (!ctx) return;
    if (ctx.state === "suspended") {
      void ctx.resume().catch(() => {});
    }
    // Silent 1-sample buffer permanently primes audio output on mobile WebKit for the active session.
    const buffer = ctx.createBuffer(1, 1, 22050);
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    source.start(0);
  } catch {
    // Ignore environments without Web Audio API
  }
}

/**
 * Run a lightweight microphone capability & permission probe before minting a LiveKit token.
 * Immediately stops temporary probe tracks so LiveKit can acquire exclusive hardware access.
 */
export async function preflightMicrophone(): Promise<MediaIssue | null> {
  const insecure = getInsecureContextIssue();
  if (insecure) return insecure;

  if (
    typeof navigator === "undefined" ||
    !navigator.mediaDevices ||
    typeof navigator.mediaDevices.getUserMedia !== "function"
  ) {
    return {
      kind: "not_found",
      title: "Microphone unavailable in this browser",
      message:
        "This browser does not expose audio capture APIs. Try Chrome, Edge, or Safari over HTTPS or localhost.",
      canRetry: false,
    };
  }

  let stream: MediaStream | null = null;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: VOICE_AUDIO_CAPTURE_OPTIONS,
      video: false,
    });
    return null;
  } catch (err) {
    return classifyMediaError(err);
  } finally {
    if (stream) {
      for (const track of stream.getTracks()) {
        track.stop();
      }
    }
  }
}
