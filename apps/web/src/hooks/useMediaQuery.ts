"use client";

import { useCallback, useSyncExternalStore } from "react";

/** Whether a CSS media query matches. The server snapshot is false (the wide
 * layout), so use it only for content that arrives after hydration. */
export function useMediaQuery(query: string): boolean {
  const subscribe = useCallback((onChange: () => void) => {
    const media = window.matchMedia(query);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, [query]);
  return useSyncExternalStore(subscribe, () => window.matchMedia(query).matches, () => false);
}
