// "Saved" in words: a form that empties or closes after a save looks the same
// as one that failed (2026-12-24 usability test). One line per save, shown in
// the corner the undo toasts use. No React here, like pendingDeletes.

export const SAVED_MS = 6000;

export interface SavedNote {
  key: number;
  message: string;
}

let notes: SavedNote[] = [];
let seq = 0;
const listeners = new Set<() => void>();

function publish(next: SavedNote[]) {
  notes = next;
  listeners.forEach((l) => l());
}

/** Show what was just saved, for a few seconds. */
export function say(message: string): void {
  const note = { key: ++seq, message };
  publish([...notes, note]);
  setTimeout(() => publish(notes.filter((n) => n !== note)), SAVED_MS);
}

export const savedNotes = {
  get: () => notes,
  subscribe(l: () => void) {
    listeners.add(l);
    return () => listeners.delete(l);
  },
};
