/**
 * The write key, held by the person using this browser — never by the build.
 *
 * Anything in a client bundle (`NEXT_PUBLIC_*`) is public, so a key baked into
 * the frontend would protect nothing. Reads need no key; a person who may spend
 * the deployment's model quota pastes the key once, and it stays in this
 * browser's localStorage until they clear it. `request()` attaches it to writes.
 */
const STORAGE_KEY = "simufish.apiKey";
const CHANGED = "simufish:api-key-changed";

export function readApiKey(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    // Storage blocked (site data disabled, some private modes): behave as "no key"
    // rather than failing every write, which matters on deployments with no key.
    return null;
  }
}

export function writeApiKey(value: string | null): void {
  const trimmed = value?.trim();
  try {
    if (trimmed) window.localStorage.setItem(STORAGE_KEY, trimmed);
    else window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    /* storage blocked: nothing can be kept, so nothing changes */
  }
  window.dispatchEvent(new Event(CHANGED));
}

/** For `useSyncExternalStore`: other tabs (storage) and this tab (custom event). */
export function subscribeApiKey(onChange: () => void): () => void {
  window.addEventListener("storage", onChange);
  window.addEventListener(CHANGED, onChange);
  return () => {
    window.removeEventListener("storage", onChange);
    window.removeEventListener(CHANGED, onChange);
  };
}
