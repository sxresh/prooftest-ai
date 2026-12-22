export const THEME_STORAGE_KEY = "prooftest-theme-preference";

export type ThemePreference = "system" | "light" | "dark";
export type ResolvedTheme = Exclude<ThemePreference, "system">;

export interface ThemeStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

export function readThemePreference(storage: ThemeStorage | null): ThemePreference {
  try {
    const value = storage?.getItem(THEME_STORAGE_KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

export function resolveTheme(preference: ThemePreference, systemPrefersDark: boolean): ResolvedTheme {
  if (preference === "system") return systemPrefersDark ? "dark" : "light";
  return preference;
}

export function saveThemePreference(storage: ThemeStorage | null, preference: ThemePreference): void {
  try {
    if (!storage) return;
    if (preference === "system") storage.setItem(THEME_STORAGE_KEY, "system");
    else storage.setItem(THEME_STORAGE_KEY, preference);
  } catch {
    // Theme selection still applies for this page when storage is unavailable.
  }
}
