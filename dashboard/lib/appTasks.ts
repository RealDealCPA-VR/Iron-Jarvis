/**
 * A TASK ANOTHER AI APP HANDED JARVIS, in plain words (next leaps 44-a,
 * idea 44; master plan R3.27).
 *
 * Claude desktop, Claude Code or Codex can hand Iron Jarvis a task over the
 * connector once the owner turns on "Let <app> hand Jarvis tasks" on that
 * app's row under Other tools (off until then, D-44.2; the daemon's
 * `mcpserver/app_work.py`). The daemon stamps such a run with the origin
 * `app:<app>`. Every surface that reads an origin says it the same way:
 *
 * - the origin chip, the Sessions filter, Running now, Time travel
 *   (`OriginChip.originLabel`): "From Claude desktop";
 * - an ask's subject in the bell (`approvalWords.runSubject`): "A task from
 *   Claude desktop", with "Stop requests from Claude desktop" on its card.
 *
 * Dependency-free on purpose (the `lib/remoteTask` rule): `lib/approvalWords`
 * and the bell import it, and many tests mock `lib/api` wholesale.
 */

/** The origin kind (the part before the first ":"). */
export const APP_KIND = "app";

/** The apps that can hand Jarvis tasks, by the daemon's id
 *  (`mcpserver/apps.LABELS`). */
export const APP_LABELS: Readonly<Record<string, string>> = {
  "claude-desktop": "Claude desktop",
  "claude-code": "Claude Code",
  codex: "Codex",
};

/** The app an `app:<app>` origin names, or "" (any other origin, or an app
 *  this version does not know). */
export function appOfOrigin(origin: string | null | undefined): string {
  const value = (origin || "").trim();
  if (!value.startsWith(`${APP_KIND}:`)) return "";
  const app = value.slice(APP_KIND.length + 1).trim();
  return app in APP_LABELS ? app : "";
}

/** The app's name ("Claude desktop"); an unknown id as it is. */
export function appLabel(app: string): string {
  return APP_LABELS[app] ?? app;
}

/** Every task another app handed in, as one kind (the Sessions page's
 *  origin filter). */
export const APP_KIND_LABEL = "From another app";

/** The chip's words: "From Claude desktop". */
export function appOriginLabel(origin: string | null | undefined): string {
  const app = appOfOrigin(origin);
  return app ? `From ${appLabel(app)}` : "";
}

/** The subject of a sentence about one such task: "A task from Claude
 *  desktop" (`app` is the origin's suffix). */
export function appTaskSubject(app: string): string {
  return `A task from ${appLabel(app.trim())}`;
}

/** The switch on the app's row under Other tools. */
export function tasksSwitchWords(label: string): string {
  return `Let ${label} hand Jarvis tasks`;
}

/** What turning it on means, said before the press that does it (G10: it
 *  spends the model's usage when the app asks, so it is offered, never on). */
export function tasksOnWords(label: string): string {
  return (
    `${label} can then ask Jarvis to do things here, like tidy a folder or redact a PDF. Each task runs ` +
    "on this PC with your usual model (it uses that model like any task), at low trust, and anything " +
    `risky waits for your OK in the bell. ${label} gets the result back, except client work and Local ` +
    "only work, which stay here with a link."
  );
}

/** The answer on a card from such a task, and its press. */
export function stopRequestsWords(label: string): string {
  return `Stop requests from ${label}`;
}

/** The daemon's switch (`POST {on}`; routes/work_map `change_app_tasks`). */
export const appTasksPath = (app: string) => `/work-record/other-apps/${encodeURIComponent(app)}/tasks`;

/** What a switch press that could not land says. */
export const TASKS_SWITCH_FAILED = "That did not work. Nothing was changed.";
