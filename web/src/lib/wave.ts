// How loud a kept recording is from its beginning to its end, for the picture that is drawn of it
// while it plays. Hark keeps a recording as a plain WAV file (16 bits; hark.py: wav16), which is read
// here as it is: no sound is decoded by the browser, and nothing is asked of it that may be missing.

export type Wave = { bars: number[]; seconds: number }; // each bar from 0 (silence) to 1 (the loudest moment)

const PER_SECOND = 9; // bars
const FEWEST = 18;
const MOST = 110;

const word = (view: DataView, at: number): string => String.fromCharCode(view.getUint8(at), view.getUint8(at + 1), view.getUint8(at + 2), view.getUint8(at + 3));

/** The levels of a recording — or null for anything that is not such a file. */
export async function levels(sound: Blob): Promise<Wave | null> {
  try {
    const view = new DataView(await sound.arrayBuffer());
    if (view.byteLength < 44 || word(view, 0) !== "RIFF" || word(view, 8) !== "WAVE") return null;
    let [channels, rate, bits] = [0, 0, 0];
    for (let at = 12; at + 8 <= view.byteLength; ) {
      const [name, size] = [word(view, at), view.getUint32(at + 4, true)];
      const from = at + 8;
      if (name === "fmt " && from + 16 <= view.byteLength) {
        if (view.getUint16(from, true) !== 1) return null; // not plain samples
        [channels, rate, bits] = [view.getUint16(from + 2, true), view.getUint32(from + 4, true), view.getUint16(from + 14, true)];
      } else if (name === "data") {
        if (bits !== 16 || !channels || !rate) return null;
        const step = 2 * channels;
        const frames = Math.floor(Math.min(size, view.byteLength - from) / step);
        const seconds = frames / rate;
        if (!frames || !(seconds > 0)) return null;
        const count = Math.min(frames, Math.max(FEWEST, Math.min(MOST, Math.round(seconds * PER_SECOND))));
        const stride = Math.max(1, Math.floor(frames / count / 400)); // of a long recording not every sample is looked at
        const peaks = Array.from({ length: count }, (_, bar) => {
          let peak = 0;
          for (let frame = Math.floor((bar * frames) / count), end = Math.floor(((bar + 1) * frames) / count); frame < end; frame += stride) {
            peak = Math.max(peak, Math.abs(view.getInt16(from + frame * step, true)));
          }
          return peak;
        });
        const loudest = Math.max(...peaks, 1);
        return { bars: peaks.map((peak) => Math.sqrt(peak / loudest)), seconds };
      }
      at = from + size + (size % 2);
    }
    return null;
  } catch {
    return null;
  }
}
