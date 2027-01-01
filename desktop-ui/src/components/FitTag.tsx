import type { Fit } from "../lib/api";

export const FITS: Record<Fit, { text: string; hint: string; look: string }> = {
  good: { text: "Fits", hint: "Fits in fast memory, so it runs at full speed.", look: "tag-good" },
  slow: { text: "Slow here", hint: "Too big for fast memory. It may run, but slowly.", look: "tag-warn" },
  "too-big": { text: "Too big", hint: "This computer does not have enough memory for it.", look: "tag-bad" },
  unsupported: { text: "Will not run", hint: "It needs other hardware or a newer engine.", look: "tag-bad" },
};

export function FitTag({ fit }: { fit: Fit }) {
  const { text, hint, look } = FITS[fit];
  return (
    <span className={`tag ${look}`} title={hint}>
      {text}
    </span>
  );
}
