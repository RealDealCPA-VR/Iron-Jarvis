/**
 * EXCEL, RIGHT NOW (v1.468.0): the chat knows what the user has in front of
 * them in Excel, the way a panel inside Excel would.
 *
 * - /health says whether Excel is running at all (`excel_open`), so nothing
 *   is asked while it is not.
 * - GET /excel/live/now gives the workbook, the sheet and the selected range:
 *   NAMES ONLY, never a cell's content. It is read when the window gains
 *   focus (the user came back from Excel to type) and on a press, never on a
 *   timer: each read starts one short-lived helper on this PC.
 * - Nothing reaches a model until the user switches "Use it in this chat" on
 *   (kept for this window in sessionStorage, and on from the start in the
 *   window opened by "Open beside Excel"). Then each message carries the
 *   three names as `excel_now`, and the daemon lets that turn look at the
 *   open workbook.
 *
 * The page never subscribes to this store: it reads `excelNowForSend()` at
 * the moment a message goes out (the composer-store rule).
 */

export type ExcelNow = {
  open: boolean;
  workbook: string;
  sheet: string;
  selection: string;
  unsaved: boolean;
  others: number;
  busy: string;
};

export const EXCEL_USE_KEY = "ij.excel.use";
/** Set while the switch is on only because this is the window opened beside
 *  a program: "1" beside Excel (idea 32-a), "word" or "powerpoint" beside
 *  those (idea 32-c). That covers that program alone; every other one waits
 *  for the user's own press. */
export const EXCEL_USE_BESIDE_KEY = "ij.excel.use.beside";

/** The programs a chat window can be opened beside (idea 32-c). */
export type BesideApp = "excel" | "word" | "powerpoint";
export const BESIDE_APPS: readonly BesideApp[] = ["excel", "word", "powerpoint"];
export const BESIDE_NAMES: Record<BesideApp, string> = { excel: "Excel", word: "Word", powerpoint: "PowerPoint" };
/** The press when the line names more than one program (no program is
 *  switched on by itself in that window). */
export const IN_FRONT_BESIDE_LABEL = "Open beside";

function besideAppOf(v: unknown): BesideApp | "" {
  if (v === "1") return "excel";
  return typeof v === "string" && (BESIDE_APPS as readonly string[]).includes(v) ? (v as BesideApp) : "";
}
export const EXCEL_NOW_MIN_GAP_MS = 2500;

export const EXCEL_OFF_LINE = "Excel is open";
export const EXCEL_USE_LABEL = "Use it in this chat";
export const EXCEL_ON_LEAD = "Working with Excel";
export const EXCEL_STOP_LABEL = "Stop";
export const EXCEL_REFRESH_LABEL = "Read the selection again";
export const EXCEL_USE_TITLE =
  "Jarvis may look at the open workbook to answer in this chat, and asks before any change. What it reads goes to the model that answers.";
export const EXCEL_BESIDE_TITLE = "A narrow chat window that stays on top, at the edge of the screen";

const NOT_OPEN: ExcelNow = { open: false, workbook: "", sheet: "", selection: "", unsaved: false, others: 0, busy: "" };

function text(v: unknown, cap: number): string {
  return typeof v === "string" ? v.slice(0, cap) : "";
}

/** The daemon's answer, whitelisted. Anything unexpected reads as not open. */
export function decodeExcelNow(raw: unknown): ExcelNow {
  if (!raw || typeof raw !== "object") return NOT_OPEN;
  const r = raw as Record<string, unknown>;
  if (r.open !== true) return { ...NOT_OPEN, busy: text(r.busy, 300) };
  const workbook = text(r.workbook, 260);
  if (!workbook) return NOT_OPEN;
  return {
    open: true,
    workbook,
    sheet: text(r.sheet, 31),
    selection: text(r.selection, 60),
    unsaved: r.unsaved === true,
    others: typeof r.others === "number" && r.others > 0 ? Math.floor(r.others) : 0,
    busy: "",
  };
}

/** "Sales!B4:B9 in Budget.xlsx" (the sheet or the selection may be unknown). */
export function excelNowWords(now: ExcelNow): string {
  const where = now.sheet && now.selection ? `${now.sheet}!${now.selection}` : now.sheet || now.selection;
  return where ? `${where} in ${now.workbook}` : now.workbook;
}

// ------------------------------------------------------------------ store --
let current: ExcelNow = NOT_OPEN;
let on = false;
let chosen = false;
let byBeside = false;
let besideApp: BesideApp | "" = "";
let loaded = false;

// The key holds "1" (on), "0" (the user pressed Stop in this window) or
// nothing (this window never chose). "0" is kept so that a Stop HOLDS: the
// window beside Excel starts on only while it never chose.
function loadOn(): void {
  if (loaded) return;
  loaded = true;
  try {
    const kept = window.sessionStorage.getItem(EXCEL_USE_KEY);
    on = kept === "1";
    chosen = kept === "1" || kept === "0";
    besideApp = on ? besideAppOf(window.sessionStorage.getItem(EXCEL_USE_BESIDE_KEY)) : "";
    byBeside = besideApp !== "";
  } catch {
    on = false;
    chosen = false;
    byBeside = false;
    besideApp = "";
  }
}

export function excelUseOn(): boolean {
  loadOn();
  return on;
}

/** Whether this window's switch was ever set, on or off. */
export function excelUseChosen(): boolean {
  loadOn();
  return chosen;
}

/** Whether the switch is on by the user's OWN press, not only because this
 *  is the window beside Excel. Word's name goes out only then (idea 32-a). */
export function excelUseByUser(): boolean {
  loadOn();
  return on && !byBeside;
}

/** The program the switch is on for BY ITSELF (the window opened beside
 *  it), or "" when it is off or on by the user's own press (idea 32-c). */
export function excelUseBesideApp(): BesideApp | "" {
  loadOn();
  return on && byBeside ? besideApp : "";
}

/** Whether what is in front in *app* may go out with a message: the switch
 *  is on by the user's own press, or by itself in the window beside *app*
 *  (idea 32-c: one program's beside window never sends another's names). */
export function excelUseOnFor(app: BesideApp): boolean {
  loadOn();
  return on && (!byBeside || besideApp === app);
}

/** `how` "beside": the window beside *app* (Excel unless named) turned it on
 *  by itself, for that program only. Any other call is the user's own press. */
export function setExcelUse(next: boolean, how?: "beside", app: BesideApp = "excel"): void {
  loaded = true;
  on = next;
  chosen = true;
  byBeside = next && how === "beside";
  besideApp = byBeside ? app : "";
  try {
    window.sessionStorage.setItem(EXCEL_USE_KEY, next ? "1" : "0");
    if (byBeside) window.sessionStorage.setItem(EXCEL_USE_BESIDE_KEY, app === "excel" ? "1" : app);
    else window.sessionStorage.removeItem(EXCEL_USE_BESIDE_KEY);
  } catch {
    /* a private window: the choice lasts while the page does */
  }
}

export function noteExcelNow(now: ExcelNow): void {
  current = now;
}

/** What a message carries: the three names, only while the user switched it
 *  on (or it is the window beside Excel) AND Excel showed a workbook at the
 *  last read. The window beside Word or PowerPoint sends no workbook name
 *  until the user's own press (idea 32-c). */
export function excelNowForSend(): { workbook: string; sheet: string; selection: string } | null {
  loadOn();
  if (!excelUseOnFor("excel") || !current.open) return null;
  return { workbook: current.workbook, sheet: current.sheet, selection: current.selection };
}

/** Tests only: back to a fresh window. */
export function resetExcelNowForTests(): void {
  current = NOT_OPEN;
  on = false;
  chosen = false;
  byBeside = false;
  besideApp = "";
  loaded = false;
}

// ----------------------------------------------------------- desktop shell --
export type ExcelShellBridge = {
  /** Idea 32-c: the program to sit beside ("" = none switched on by itself);
   *  an older desktop app takes no argument and sits beside Excel. */
  openBeside: (app?: BesideApp | "") => Promise<{ ok: boolean } | null>;
  beside: () => boolean;
  /** Idea 32-c: the program this window was opened beside; an older desktop
   *  app has none, and its beside window is Excel's. */
  besideApp?: () => string;
  onBeside: (cb: (beside: boolean, app?: string) => void) => () => void;
};

/** The program the window was opened beside, from the bridge: Excel when the
 *  bridge cannot say (the v1.468.0 contract), "" when it says none. */
export function besideAppOfShell(shell: ExcelShellBridge, said?: unknown): BesideApp | "" {
  if (said !== undefined) return said === "" ? "" : besideAppOf(said) || "excel";
  if (typeof shell.besideApp !== "function") return "excel";
  try {
    const got = shell.besideApp();
    return got === "" ? "" : besideAppOf(got) || "excel";
  } catch {
    return "excel";
  }
}

/** The desktop app's "beside Excel" bridge, or null in a browser or on an
 *  older desktop app. */
export function excelShellBridge(): ExcelShellBridge | null {
  if (typeof window === "undefined") return null;
  try {
    const b = (window as unknown as { ironjarvis?: { excel?: Partial<ExcelShellBridge> } }).ironjarvis?.excel;
    return b && typeof b.openBeside === "function" && typeof b.beside === "function" && typeof b.onBeside === "function"
      ? (b as ExcelShellBridge)
      : null;
  } catch {
    return null;
  }
}
