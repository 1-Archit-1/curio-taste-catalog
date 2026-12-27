import type { components } from "../api/schema";

type SettingsResponse = components["schemas"]["SettingsResponse"];
type KeyType = components["schemas"]["KeyType"];

export const KEY_NAMES: Record<KeyType, string> = {
  tmdb: "TMDB",
  gemini: "Gemini",
  openai: "OpenAI",
  anthropic: "Anthropic",
  openrouter: "OpenRouter",
  simkl: "Simkl",
};

export type KeyState = "saved" | "paused" | "missing";

export function keyState(
  settings: SettingsResponse | null,
  keyType: string,
): KeyState {
  const info = settings?.keys[keyType];
  if (!info?.configured) return "missing";
  return info.paused_reason ? "paused" : "saved";
}

/** Joins key names for a sentence: "TMDB", "TMDB and Gemini". */
function joinNames(names: string[]): string {
  return names.length < 2
    ? (names[0] ?? "")
    : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

/** What is blocked and why, in words that name the keys. `null` when nothing is blocked. */
function blockedReason(
  settings: SettingsResponse,
  keyTypes: string[],
  action: string,
): string | null {
  const missing = keyTypes.filter((k) => keyState(settings, k) === "missing");
  const paused = keyTypes.filter((k) => keyState(settings, k) === "paused");
  const name = (k: string) => KEY_NAMES[k as KeyType] ?? k;
  if (missing.length > 0) {
    const keys = joinNames(missing.map(name));
    return `Add ${missing.length > 1 ? "your" : "a"} ${keys} key${missing.length > 1 ? "s" : ""} in Settings to ${action}.`;
  }
  if (paused.length > 0) {
    const keys = joinNames(paused.map(name));
    return `Your ${keys} key ${paused.length > 1 ? "are" : "is"} paused. Replace it in Settings to ${action}.`;
  }
  return null;
}

export interface KeyGate {
  /** Why the prompt box is locked, or `null`. It needs TMDB and the selected LLM's key. */
  promptBlocked: string | null;
  /** Why Regenerate is locked by keys, or `null`. It needs only TMDB (ADR 0011). */
  regenerateBlocked: string | null;
  llmName: string;
}

export function keyGate(settings: SettingsResponse | null): KeyGate {
  if (!settings) {
    return { promptBlocked: null, regenerateBlocked: null, llmName: "LLM" };
  }
  return {
    promptBlocked: blockedReason(
      settings,
      ["tmdb", settings.llm_provider],
      "write a prompt",
    ),
    regenerateBlocked: blockedReason(settings, ["tmdb"], "regenerate"),
    llmName: KEY_NAMES[settings.llm_provider] ?? settings.llm_provider,
  };
}
