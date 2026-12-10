/**
 * Zero-dependency Web Audio API continuous victory chime alarm.
 * Rings repeatedly until the user manually views/acknowledges the won GPU card.
 */

let audioCtx: AudioContext | null = null;
let loopTimer: number | null = null;
let ringing = false;

function getCtx(): AudioContext | null {
  if (typeof window === 'undefined') return null;
  const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctx) return null;
  if (!audioCtx) {
    audioCtx = new Ctx();
  }
  if (audioCtx.state === 'suspended') {
    audioCtx.resume().catch(() => {});
  }
  return audioCtx;
}

/** Call on user gesture (button click) to ensure browser autoplay policy allows later alarm sound. */
export function unlockAlarmAudio(): void {
  getCtx();
}

/** Play a crisp, unmistakable 4-note rising victory chime (C5 -> E5 -> G5 -> C6). */
export function playVictoryChime(volume = 0.28): void {
  const ctx = getCtx();
  if (!ctx) return;

  const notes = [523.25, 659.25, 783.99, 1046.5];
  const now = ctx.currentTime;

  notes.forEach((freq, idx) => {
    const start = now + idx * 0.13;
    const duration = idx === notes.length - 1 ? 0.55 : 0.24;

    const osc = ctx.createOscillator();
    const harmonic = ctx.createOscillator();
    const gain = ctx.createGain();

    osc.type = 'triangle';
    osc.frequency.setValueAtTime(freq, start);

    harmonic.type = 'sine';
    harmonic.frequency.setValueAtTime(freq * 2, start);

    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(volume, start + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + duration);

    osc.connect(gain);
    harmonic.connect(gain);
    gain.connect(ctx.destination);

    osc.start(start);
    harmonic.start(start);
    osc.stop(start + duration + 0.03);
    harmonic.stop(start + duration + 0.03);
  });
}

export function startContinuousWinAlarm(intervalMs = 3200): void {
  if (ringing) return;
  ringing = true;
  playVictoryChime();
  loopTimer = window.setInterval(() => {
    if (ringing) {
      playVictoryChime();
    }
  }, intervalMs);
}

export function stopContinuousWinAlarm(): void {
  ringing = false;
  if (loopTimer !== null) {
    window.clearInterval(loopTimer);
    loopTimer = null;
  }
}

export function isWinAlarmRinging(): boolean {
  return ringing;
}
