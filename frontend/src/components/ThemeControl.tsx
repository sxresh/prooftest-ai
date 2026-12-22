import { useTheme } from "../lib/ThemeProvider";
import type { ThemePreference } from "../lib/theme";

const options: Array<{ value: ThemePreference; label: string }> = [
  { value: "system", label: "System" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

export function ThemeControl() {
  const { preference, setPreference } = useTheme();

  return (
    <fieldset className="theme-control" aria-describedby="theme-control-help">
      <legend>Appearance</legend>
      <p id="theme-control-help">Choose a theme, or follow your device setting.</p>
      <div className="theme-control-options">
        {options.map(({ value, label }) => (
          <label className="theme-control-option" key={value}>
            <input
              checked={preference === value}
              name="theme-preference"
              onChange={() => setPreference(value)}
              type="radio"
              value={value}
            />
            <span>{label}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}
